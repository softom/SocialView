#!/usr/bin/env python3
"""
Практика 2026 — обогащение реплик LLM-разметкой (enrich).

Отдельный слой поверх сбора: из сырого `text` извлекает тему, аудиторию,
мотивацию, тональность и — главное — `relevant` (чистка шума). См. бриф
`Данные/Обогащение — enrich (постановка).md` и словари в `Данные/Схема БД.md`.

Провайдер LLM — Polza.AI (OpenAI-совместимый шлюз): base_url + Bearer-ключ,
модели вида `provider/model` (напр. `openai/gpt-4o-mini`,
`anthropic/claude-3.7-sonnet`). Код провайдер-агностичен: любой
OpenAI-совместимый эндпоинт подойдёт — важны POLZA_BASE_URL / POLZA_API_KEY.

Идемпотентно: размечаются только необработанные строки (`relevant IS NULL`),
батчами. Провал разметки батча оставляет строки NULL — повторный запуск их
догонит. Keyset-пагинация (id > last) не даёт зациклиться на «трудных» строках
в рамках одного прогона.

Использование:
  python enrich.py --stats                          # прогресс разметки
  python enrich.py --dry-run --limit 40             # прогон без записи в БД
  python enrich.py --limit 2000                     # разметить первые 2000
  python enrich.py                                  # разметить всё оставшееся
  python enrich.py --model anthropic/claude-3.7-sonnet --batch-size 15

Окружение (scripts/.env):
  DATABASE_URL       — как у сборщика (praktika)
  POLZA_API_KEY      — ключ Polza.AI (Bearer)
  POLZA_BASE_URL     — по умолч. https://api.polza.ai/api/v1
  POLZA_MODEL        — по умолч. openai/gpt-4o-mini
"""
import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import psycopg2

HERE = Path(__file__).resolve().parent

# Консоль Windows часто cp1252 — форсим UTF-8, чтобы print с кириллицей не падал.
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


# ─────────────────────────── окружение ───────────────────────────

def load_env(path=None):
    """Читает scripts/.env (KEY=VALUE) в os.environ, не перетирая уже заданные."""
    p = Path(path) if path else HERE / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def require(key: str) -> str:
    v = os.environ.get(key)
    if not v:
        sys.exit(f"[!] Не задан {key}. Впиши значение в scripts/.env.")
    return v


# ─────────────── контролируемые словари (из [[Схема БД]]) ───────────────
# Расширять — ТОЛЬКО по согласованию: срезы должны быть сравнимы между городами.

THEME_TAGS = [
    "среда_благоустройство", "общепит", "досуг_культура", "транспорт",
    "ЖКХ_инфраструктура", "безопасность", "работа_экономика", "туризм",
    "власть_услуги", "найм_вакансии", "прочее",
]

MOTIVATION = [
    "целевая_дестинация", "паломничество", "культура_наследие",
    "событие_фестиваль", "гастро", "природа_актив", "досуг_погулять",
    "транзит_попути", "работа_маятник", "родня_ностальгия", "прочее",
]

AUDIENCE = ["турист", "житель"]

# Тональность модель отдаёт меткой (стабильнее непрерывной шкалы),
# а в БД пишем numeric −1 / 0 / +1.
SENTIMENT_MAP = {"negative": -1, "neutral": 0, "positive": 1,
                 "негатив": -1, "нейтрал": 0, "позитив": 1}


# ─────────────────────────── промпт ───────────────────────────

def build_system_prompt() -> str:
    """System-префикс: единый для всех батчей (провайдер может его кэшировать)."""
    return (
        "Ты — аналитик городской среды. Размечаешь реплики из городских пабликов "
        "трёх малых городов России (Суздаль, Рыбное, Михайлов). Для каждой реплики "
        "верни строгий JSON. Отвечай ТОЛЬКО JSON-массивом, без пояснений.\n\n"

        "ГЛАВНАЯ ЗАДАЧА — поле relevant (bool): реплика про городскую среду нашего "
        "города или шум? relevant=false, если это:\n"
        "  • фамилия «Михайлов» (Борис/Сергей Михайлов, хоккей, ТОП-100), а не город;\n"
        "  • общерязанская/областная новость без привязки к нашему городу;\n"
        "  • спам, реклама, барахолка, боты, потеряшки, поздравления, репосты;\n"
        "  • «рыбное» как блюдо/еда, а не город Рыбное;\n"
        "  • федеральная политика.\n"
        "relevant=true — про благоустройство, общепит, досуг, транспорт, ЖКХ, "
        "безопасность, работу, власть/услуги, «третьи места».\n"
        "ИСКЛЮЧЕНИЕ: объявления о вакансиях/найме/подработках — relevant=true с тегом "
        "найм_вакансии (это НЕ барахолка-товары, которая false).\n\n"

        "Поля каждого объекта:\n"
        "  n          — номер реплики из входа (целое; вернуть ОБЯЗАТЕЛЬНО);\n"
        "  relevant   — true|false;\n"
        f"  audience   — одно из {AUDIENCE} (турист vs житель по формулировкам);\n"
        "  sentiment  — negative|neutral|positive;\n"
        f"  theme_tags — массив из словаря {THEME_TAGS} (1–3 тега; при нерелевантной — [\"прочее\"]);\n"
        f"  motivation — одно из {MOTIVATION} ИЛИ null; заполняй ТОЛЬКО если мотив «почему едет» явно в тексте (разреженное поле);\n"
        "  retention  — для жителя: \"остаётся\" | \"уезжает\" + краткая причина, ИЛИ null. "
        "ТОЛЬКО если автор прямо пишет о своём решении жить в городе или уехать. "
        "Жалоба на снег/сервис/цены сама по себе — это НЕ retention, оставь null;\n"
        "  lang       — ISO-код языка реплики (обычно \"ru\").\n\n"

        "КАРТА ТЕМ (для relevant=true подбирай КОНКРЕТНЫЙ тег; «прочее» — только если "
        "реально ничего не подходит):\n"
        "  канализация/стоки/отопление/вода/электричество/вывоз мусора/свалки → ЖКХ_инфраструктура;\n"
        "  дворы/парки/детские и спортплощадки/озеленение/лавочки/тротуары/уборка территории → среда_благоустройство;\n"
        "  дороги/снег на дорогах/ямы/парковка/автобусы/электрички/маршрутки → транспорт;\n"
        "  кафе/столовые/рестораны/еда вне дома → общепит;\n"
        "  музеи/ДК/концерты/фестивали/кино/выставки/спорт-события → досуг_культура;\n"
        "  преступность/освещение/происшествия/безопасность → безопасность;\n"
        "  обсуждения рынка труда/зарплаты/закрытие предприятий/безработица → работа_экономика;\n"
        "  объявления о вакансиях/подработках/найме («требуется», «ищу работника», разовые гиги) → найм_вакансии (НЕ работа_экономика);\n"
        "  достопримечательности/приезжие/турпоток/экскурсии → туризм;\n"
        "  администрация/госуслуги/МФЦ/жалобы во власть/благоустройство от властей → власть_услуги.\n\n"

        "Верни JSON-массив ровно с таким же числом объектов, как реплик на входе, "
        "сохраняя поле n."
    )


def build_user_prompt(batch) -> str:
    """batch: список (n, text). Компактный нумерованный список реплик."""
    lines = [f"[{n}] {text.strip()[:1200]}" for n, text in batch]
    return "Размечай реплики:\n" + "\n".join(lines)


# ─────────────────────────── LLM-клиент ───────────────────────────

def make_client():
    """OpenAI-совместимый клиент Polza.AI. Импорт ленивый (для --stats не нужен)."""
    try:
        from openai import OpenAI
    except ImportError:
        sys.exit("[!] Нужен пакет openai:  pip install openai")
    return OpenAI(
        base_url=os.environ.get("POLZA_BASE_URL", "https://api.polza.ai/api/v1"),
        api_key=require("POLZA_API_KEY"),
    )


_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


def _extract_json(text: str):
    """Достаёт JSON-массив из ответа (снимает ```-обёртку, ищет [ ... ])."""
    m = _JSON_FENCE.search(text)
    if m:
        text = m.group(1)
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("в ответе нет JSON-массива")
    return json.loads(text[start:end + 1])


def _llm_json(client, model, messages, retries=2, max_tokens=6000):
    """Один вызов: messages → dict {n: объект}. Короткие ретраи, бросает при неудаче."""
    last_err = None
    for attempt in range(retries):
        try:
            resp = client.chat.completions.create(
                model=model, messages=messages, temperature=0, max_tokens=max_tokens,
            )
            arr = _extract_json(resp.choices[0].message.content)
            return {int(o["n"]): o for o in arr if "n" in o}
        except Exception as e:                       # noqa: BLE001 — сеть/парсинг/лимиты
            last_err = e
            time.sleep(1 + attempt)                  # 1s, 2s
    raise RuntimeError(str(last_err)[:120])


def _split_classify(sys_fn, usr_fn, client, model, batch):
    """Устойчивость: если батч не распарсился — дробим пополам до одного текста.
    Так битый JSON теряет максимум ОДИН текст, а не весь батч."""
    try:
        return _llm_json(client, model, [
            {"role": "system", "content": sys_fn()},
            {"role": "user", "content": usr_fn(batch)},
        ])
    except Exception as e:                           # noqa: BLE001
        if len(batch) <= 1:
            print(f"  ! пропущен 1 текст: {e}", file=sys.stderr)
            return {}
        mid = len(batch) // 2
        left = _split_classify(sys_fn, usr_fn, client, model, batch[:mid])
        right = _split_classify(sys_fn, usr_fn, client, model, batch[mid:])
        return {**left, **right}


def classify_batch(client, model, batch):
    """Реплики community: батч (n,text) → {n: разметка}, с дроблением при сбое."""
    return _split_classify(build_system_prompt, build_user_prompt, client, model, batch)


def build_review_system_prompt() -> str:
    """System для отзывов о местах (Яндекс). Тональность НЕ размечаем — есть рейтинг."""
    return (
        "Ты размечаешь отзывы о местах (Яндекс.Карты) в малых городах России "
        "(Суздаль, Рыбное, Михайлов, Скопин). Верни строгий JSON — ТОЛЬКО JSON-массив.\n"
        "Тональность НЕ нужна: она задана рейтингом (1–5★), он дан во входе как контекст.\n\n"
        "Поля каждого объекта:\n"
        "  n          — номер отзыва из входа (целое, ОБЯЗАТЕЛЬНО);\n"
        f"  audience   — одно из {AUDIENCE}: турист (тургруппа, «must-see», языковой барьер, "
        "трасса, «были проездом») vs житель (рамка «для нашего городка», ходит регулярно, "
        "претензии к сервису/содержанию);\n"
        f"  theme_tags — 1–3 из словаря {THEME_TAGS} по сути места/отзыва "
        "(кафе/столовая→общепит; музей/ДК/театр→досуг_культура; достопримечательность/кремль→туризм; "
        "парк/набережная/сквер→среда_благоустройство; гостиница→туризм; дорога/парковка→транспорт);\n"
        f"  motivation — одно из {MOTIVATION} ТОЛЬКО если мотив «зачем приехал» ЯВНО назван в тексте "
        "(гастро, паломничество, культура_наследие, событие_фестиваль, природа_актив, транзит_попути…); "
        "иначе null. НЕ подставляй «прочее» по умолчанию: нет явного мотива = null;\n"
        "  lang       — ISO-код языка (обычно \"ru\").\n\n"
        "Категория места и рейтинг даны в квадратных скобках — используй как контекст. "
        "Верни массив ровно с тем же числом объектов, что отзывов на входе, сохраняя n."
    )


def build_review_user_prompt(batch) -> str:
    """batch: список (n, text, rating, category)."""
    lines = [f"[{n}] ({rating or '?'}★, {cat or 'место'}) {text.strip()[:1000]}"
             for n, text, rating, cat in batch]
    return "Размечай отзывы:\n" + "\n".join(lines)


def classify_reviews_batch(client, model, batch):
    """Отзывы reviews: батч (n,text,rating,category) → {n: разметка}, с дроблением."""
    return _split_classify(build_review_system_prompt, build_review_user_prompt,
                           client, model, batch)


# ─────────────────────── нормализация разметки ───────────────────────

def normalize(o: dict) -> dict:
    """Приводит объект LLM к значениям БД; чистит от галлюцинаций словаря."""
    tags = [t for t in (o.get("theme_tags") or []) if t in THEME_TAGS]
    if not tags:
        tags = ["прочее"]
    audience = o.get("audience") if o.get("audience") in AUDIENCE else None
    motivation = o.get("motivation") if o.get("motivation") in MOTIVATION else None
    sentiment = SENTIMENT_MAP.get(str(o.get("sentiment", "")).lower())
    retention = o.get("retention") or None
    if isinstance(retention, str) and len(retention) > 200:
        retention = retention[:200]
    lang = (o.get("lang") or "ru")[:8]
    return {
        "relevant": bool(o.get("relevant")),
        "audience": audience,
        "sentiment": sentiment,
        "theme_tags": tags,
        "motivation": motivation,
        "retention": retention,
        "lang": lang,
    }


def normalize_review(o: dict) -> dict:
    """Разметка отзыва → значения БД (reviews: без relevant/sentiment/retention)."""
    tags = [t for t in (o.get("theme_tags") or []) if t in THEME_TAGS] or ["прочее"]
    return {
        "audience": o.get("audience") if o.get("audience") in AUDIENCE else None,
        "motivation": o.get("motivation") if o.get("motivation") in MOTIVATION else None,
        "theme_tags": tags,
        "lang": (o.get("lang") or "ru")[:8],
    }


# Сигнатурные маркеры городов (бренд/слава) — детерминированно по ключевым словам,
# добавляются к theme_tags СВЕРХ функциональных тем. Не в THEME_TAGS (это не тема, а сущность).
IDENTITY = [
    ("кружево", re.compile(r"кружев", re.I)),                       # бренд Михайлова
    ("скопинский_маньяк", re.compile(r"маньяк|мохов", re.I)),       # тёмная слава Скопина
    ("керамика", re.compile(r"керамик|гончар", re.I)),             # бренд Скопина
]

# Иерархия «город → сигнатуры» — из канонической таблицы city_places.json
# (единый источник истины; добавили город/сигнатуру в JSON → появилось в разметке и на дашборде).
# Keyword-паттерн сигнатуры задаётся в IDENTITY выше; если тега там нет — он не будет детектиться.
def load_city_signatures(path=None):
    p = Path(path) if path else HERE / "city_places.json"
    try:
        cities = json.loads(p.read_text(encoding="utf-8")).get("cities", [])
        sig = {c["city"]: c.get("signatures", []) for c in cities if c.get("signatures")}
        if sig:
            return sig
    except Exception:
        pass
    return {"Михайлов": ["кружево"], "Скопин": ["скопинский_маньяк", "керамика"]}  # fallback


CITY_SIGNATURES = load_city_signatures()


def add_identity(tags, text):
    """Дописывает сигнатурные теги, если текст их упоминает (без дублей)."""
    out = list(tags)
    for tag, rx in IDENTITY:
        if tag not in out and rx.search(text or ""):
            out.append(tag)
    return out


# ─────────────────────────── БД ───────────────────────────

# Дедуп: метим по тексту (md5-предикат — под индекс ix_comments_text_md5,
# text=%(text)s — точная сверка от коллизий). Одним UPDATE красим все копии.
UPDATE_SQL = """
    UPDATE community_comments
       SET relevant=%(relevant)s, relevant_resident=%(relevant)s,
           track=COALESCE(track,'resident'),
           audience=%(audience)s, sentiment=%(sentiment)s,
           theme_tags=%(theme_tags)s, motivation=%(motivation)s,
           retention=%(retention)s, lang=%(lang)s
     WHERE relevant IS NULL AND md5(text)=md5(%(text)s) AND text=%(text)s
"""


def fetch_pending_texts(conn, after_text, limit):
    """Keyset по тексту: следующие УНИКАЛЬНЫЕ необработанные тексты (text > after_text).
    Дедуп — один и тот же текст размечаем один раз, метки ставим всем его копиям."""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT DISTINCT text FROM community_comments
                WHERE relevant IS NULL AND text IS NOT NULL AND text <> ''
                  AND text > %s
                ORDER BY text LIMIT %s""",
            (after_text, limit),
        )
        return [r[0] for r in cur.fetchall()]


# reviews: без дедупа (тема зависит от места) — размечаем по строке (id).
UPDATE_REVIEWS_SQL = """
    UPDATE reviews
       SET lang=%(lang)s, audience=%(audience)s,
           motivation=%(motivation)s, theme_tags=%(theme_tags)s
     WHERE id=%(id)s
"""


def fetch_pending_reviews(conn, after_id, limit):
    """Keyset по id: неразмеченные отзывы (theme_tags IS NULL) + категория места как контекст."""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT r.id, r.text, r.rating, COALESCE(p.category, '')
                 FROM reviews r LEFT JOIN places p ON r.place_id = p.id
                WHERE r.theme_tags IS NULL AND r.text IS NOT NULL AND r.text <> ''
                  AND r.id > %s
                ORDER BY r.id LIMIT %s""",
            (after_id, limit),
        )
        return cur.fetchall()


# ─────────────────────────── прогон ───────────────────────────

def run(conn, args):
    client = make_client()
    model = args.model
    superbatch = args.batch_size * args.concurrency * 2  # умеренная очередь: и потоки заняты, и коммиты чаще — потоки не простаивают на барьере
    after_text, texts_done, rows_labeled = "", 0, 0
    print(f"enrich → модель={model} · батч={args.batch_size} · "
          f"параллельно={args.concurrency} · дедуп по тексту"
          f"{' · DRY-RUN' if args.dry_run else ''}")

    while True:
        if args.limit and texts_done >= args.limit:
            break
        take = superbatch
        if args.limit:
            take = min(take, args.limit - texts_done)
        texts = fetch_pending_texts(conn, after_text, take)
        if not texts:
            break

        # локальная нумерация n → text, чтобы надёжно вернуть разметку на текст
        text_by_n, batches, n = {}, [], 0
        for i in range(0, len(texts), args.batch_size):
            b = []
            for t in texts[i:i + args.batch_size]:
                n += 1
                text_by_n[n] = t
                b.append((n, t))
            batches.append(b)

        # LLM-вызовы конкурентно (сеть); запись в БД — в главном потоке
        results = {}
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = [pool.submit(classify_batch, client, model, b) for b in batches]
            for fut in futures:
                try:
                    results.update(fut.result())
                except Exception as e:               # noqa: BLE001
                    print(f"  ! {e}", file=sys.stderr)

        labeled_texts, batch_rows, shown = 0, 0, 0
        with conn.cursor() as cur:
            for nn, obj in results.items():
                t = text_by_n.get(nn)
                if t is None:
                    continue
                row = normalize(obj)
                row["text"] = t
                row["theme_tags"] = add_identity(row["theme_tags"], t)
                if args.dry_run:
                    if shown < args.show:
                        print(f"  rel={str(row['relevant']):<5} {str(row['audience']):<7} "
                              f"s={row['sentiment']!s:<2} {row['theme_tags']} "
                              f"mot={row['motivation']}  «{t[:55]}»")
                        shown += 1
                    continue
                cur.execute(UPDATE_SQL, row)
                labeled_texts += 1
                batch_rows += cur.rowcount            # строк с этим текстом (дедуп-множитель)
        if not args.dry_run:
            conn.commit()

        texts_done += len(texts)
        rows_labeled += batch_rows
        after_text = texts[-1]                        # двигаем keyset по тексту
        miss = len(texts) - len(results)
        if args.dry_run:
            print(f"  · {len(results)} текстов размечено"
                  + (f" · {miss} не вернулись" if miss else "")
                  + f" · всего текстов {texts_done}")
        else:
            print(f"  +{labeled_texts} текстов → {batch_rows} строк"
                  + (f" · {miss} не вернулись (догоним позже)" if miss else "")
                  + f" · итого текстов {texts_done}, строк {rows_labeled}")

    tail = " (dry-run, БД не менялась)" if args.dry_run else f", строк размечено {rows_labeled}"
    print(f"\nГотово. Уникальных текстов за прогон: {texts_done}{tail}.")


def run_reviews(conn, args):
    """Прогон по praktika.reviews (по строке, с контекстом места). Идемпотентно: theme_tags IS NULL."""
    client = make_client()
    model = args.model
    superbatch = args.batch_size * args.concurrency * 2  # умеренная очередь: и потоки заняты, и коммиты чаще
    after_id, processed = 0, 0
    print(f"enrich reviews → модель={model} · батч={args.batch_size} · "
          f"параллельно={args.concurrency}{' · DRY-RUN' if args.dry_run else ''}")

    while True:
        if args.limit and processed >= args.limit:
            break
        take = superbatch
        if args.limit:
            take = min(take, args.limit - processed)
        rows = fetch_pending_reviews(conn, after_id, take)
        if not rows:
            break

        id_by_n, txt_by_n, batches, n = {}, {}, [], 0
        for i in range(0, len(rows), args.batch_size):
            b = []
            for rid, txt, rating, cat in rows[i:i + args.batch_size]:
                n += 1
                id_by_n[n] = rid
                txt_by_n[n] = txt
                b.append((n, txt, rating, cat))
            batches.append(b)

        results = {}
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = [pool.submit(classify_reviews_batch, client, model, b) for b in batches]
            for fut in futures:
                try:
                    results.update(fut.result())
                except Exception as e:               # noqa: BLE001
                    print(f"  ! {e}", file=sys.stderr)

        done_n, shown = 0, 0
        with conn.cursor() as cur:
            for nn, obj in results.items():
                rid = id_by_n.get(nn)
                if rid is None:
                    continue
                row = normalize_review(obj)
                row["id"] = rid
                row["theme_tags"] = add_identity(row["theme_tags"], txt_by_n.get(nn, ""))
                if args.dry_run:
                    if shown < args.show:
                        print(f"  {str(row['audience'] or '-'):<7} "
                              f"{','.join(row['theme_tags']):<24} mot={row['motivation']}")
                        shown += 1
                    continue
                cur.execute(UPDATE_REVIEWS_SQL, row)
                done_n += 1
        if not args.dry_run:
            conn.commit()

        processed += len(rows)
        after_id = rows[-1][0]
        miss = len(rows) - len(results)
        cnt = len(results) if args.dry_run else done_n
        print(f"  +{cnt} отзывов" + (f" · {miss} не вернулись (догоним позже)" if miss else "")
              + f" · всего {processed}")

    print(f"\nГотово (reviews). Обработано за прогон: {processed}."
          + (" (dry-run, БД не менялась)" if args.dry_run else ""))


# ─────────────────────────── статистика ───────────────────────────

def stats(conn):
    cur = conn.cursor()
    cur.execute("SET search_path TO praktika,public")
    cur.execute("""
        SELECT count(*) total,
               count(*) FILTER (WHERE relevant IS NOT NULL) done,
               count(*) FILTER (WHERE relevant IS TRUE)  rel,
               count(*) FILTER (WHERE relevant IS FALSE) noise
          FROM community_comments""")
    total, done, rel, noise = cur.fetchone()
    pct = f"{done / total * 100:.1f}%" if total else "—"
    print("=" * 60)
    print("ПРОГРЕСС ОБОГАЩЕНИЯ (enrich)")
    print("=" * 60)
    print(f"  всего реплик:       {total}")
    print(f"  размечено:          {done}  ({pct})")
    print(f"  осталось:           {total - done}")
    if done:
        print(f"  релевантных:        {rel}  ({rel / done * 100:.1f}% от размеченных)")
        print(f"  шум (relevant=F):   {noise}")
    print("\nПО ГОРОДАМ (релевантные / размечено / всего):")
    cur.execute("""
        SELECT city, count(*) total,
               count(*) FILTER (WHERE relevant IS NOT NULL) done,
               count(*) FILTER (WHERE relevant IS TRUE) rel
          FROM community_comments GROUP BY city ORDER BY total DESC""")
    for city, t, d, r in cur.fetchall():
        print(f"  {city:<10} {r:>6} / {d:>6} / {t:>6}")
    print("\nТОП тем (по релевантным репликам):")
    cur.execute("""
        SELECT unnest(theme_tags) tag, count(*) n
          FROM community_comments WHERE relevant IS TRUE
         GROUP BY tag ORDER BY n DESC""")
    for tag, n in cur.fetchall():
        print(f"  {tag:<24} {n}")
    cur.close()


def reviews_stats(conn):
    """Прогресс разметки отзывов + агрегаты (звёзды ↔ аудитория/темы)."""
    cur = conn.cursor()
    cur.execute("SET search_path TO praktika,public")
    cur.execute("SELECT count(*), count(*) FILTER (WHERE theme_tags IS NOT NULL) FROM reviews")
    total, done = cur.fetchone()
    print("=" * 60)
    print("ПРОГРЕСС ОБОГАЩЕНИЯ ОТЗЫВОВ (reviews)")
    print("=" * 60)
    print(f"  всего отзывов:  {total}")
    print(f"  размечено:      {done}" + (f"  ({done / total * 100:.1f}%)" if total else ""))
    print(f"  осталось:       {total - done}")
    if done:
        cur.execute("""SELECT round(avg(rating), 2), count(*) FROM reviews
                        WHERE rating IS NOT NULL""")
        avg, rc = cur.fetchone()
        print(f"  ср. рейтинг:    {avg}  (по {rc})")
        print("\n  Аудитория (размеченные):")
        cur.execute("""SELECT audience, count(*), round(avg(rating), 2) FROM reviews
                        WHERE audience IS NOT NULL GROUP BY 1 ORDER BY 2 DESC""")
        for a, n, ar in cur.fetchall():
            print(f"    {a:<10} {n:>5}   ср.★ {ar}")
        print("  Топ тем:")
        cur.execute("""SELECT unnest(theme_tags), count(*) FROM reviews
                        WHERE theme_tags IS NOT NULL GROUP BY 1 ORDER BY 2 DESC""")
        for t, n in cur.fetchall():
            print(f"    {t:<22} {n}")
    cur.close()


def stats_html(conn, path):
    """Живой HTML-дашборд обогащения (проценты + агрегаты). Auto-refresh 60s."""
    cur = conn.cursor()
    cur.execute("SET search_path TO praktika,public")
    cur.execute("""SELECT count(*), count(*) FILTER (WHERE relevant IS NOT NULL),
                          count(*) FILTER (WHERE relevant IS TRUE)
                     FROM community_comments""")
    total, done, rel = cur.fetchone()
    pct = done / total * 100 if total else 0
    relpct = rel / done * 100 if done else 0
    cur.execute("""SELECT city, count(*) t,
                          count(*) FILTER (WHERE relevant IS NOT NULL) d,
                          count(*) FILTER (WHERE relevant IS TRUE) r,
                          count(*) FILTER (WHERE relevant IS TRUE AND audience='турист') tur
                     FROM community_comments GROUP BY city ORDER BY t DESC""")
    cities = cur.fetchall()
    cur.execute("""SELECT unnest(theme_tags), count(*) FROM community_comments
                    WHERE relevant IS TRUE GROUP BY 1 ORDER BY 2 DESC""")
    themes = cur.fetchall()
    cur.execute("""SELECT audience, count(*) FROM community_comments
                    WHERE relevant IS TRUE AND audience IS NOT NULL GROUP BY 1""")
    aud = dict(cur.fetchall())
    cur.execute("""SELECT sentiment, count(*) FROM community_comments
                    WHERE relevant IS TRUE AND sentiment IS NOT NULL GROUP BY 1""")
    sent = {int(k): v for k, v in cur.fetchall()}
    # --- отзывы (reviews): двойное зеркало ---
    cur.execute("SELECT count(*), count(*) FILTER (WHERE theme_tags IS NOT NULL) FROM reviews")
    rv_total, rv_done = cur.fetchone()
    rv_avg, rdist, rv_aud, rv_themes = None, {}, {}, []
    if rv_total:
        cur.execute("SELECT round(avg(rating),2) FROM reviews WHERE rating IS NOT NULL")
        rv_avg = cur.fetchone()[0]
        cur.execute("SELECT rating, count(*) FROM reviews WHERE rating BETWEEN 1 AND 5 GROUP BY 1")
        rdist = {int(k): v for k, v in cur.fetchall()}
        cur.execute("""SELECT audience, count(*), round(avg(rating),2) FROM reviews
                        WHERE audience IS NOT NULL GROUP BY 1""")
        rv_aud = {a: (n, ar) for a, n, ar in cur.fetchall()}
        cur.execute("""SELECT unnest(theme_tags), count(*) FROM reviews
                        WHERE theme_tags IS NOT NULL GROUP BY 1 ORDER BY 2 DESC LIMIT 8""")
        rv_themes = cur.fetchall()
    # иерархия «город → сигнатуры»
    sig_data = {}
    for _city, _tags in CITY_SIGNATURES.items():
        rowsig = []
        for _tg in _tags:
            cur.execute("""SELECT count(*), round(avg(sentiment),2)
                             FROM community_comments WHERE city=%s AND %s=ANY(theme_tags)""",
                        (_city, _tg))
            _cnt, _av = cur.fetchone()
            rowsig.append((_tg, _cnt, _av))
        sig_data[_city] = rowsig
    cur.close()

    def bar(p):
        return f"<div class=bar><span style='width:{max(0,min(100,p)):.1f}%'></span></div>"

    crows = ""
    for city, t, d, r, tur in cities:
        dp = d / t * 100 if t else 0
        rp = r / d * 100 if d else 0
        tp = tur / r * 100 if r else 0
        crows += (f"<tr><td>{city}</td><td>{t}</td>"
                  f"<td>{d} <span class=m>{dp:.0f}%</span>{bar(dp)}</td>"
                  f"<td>{r} <span class=m>{rp:.0f}%</span></td>"
                  f"<td>{tur} <span class=m>{tp:.0f}%</span></td></tr>")
    maxn = max((n for _, n in themes), default=1)
    trows = ""
    for tag, n in themes:
        share = n / rel * 100 if rel else 0
        trows += (f"<div class=trow><div class=tl>{tag}</div>"
                  f"<div class=tbar><span style='width:{n / maxn * 100:.1f}%'></span></div>"
                  f"<div class=tn>{n} <span class=m>{share:.0f}%</span></div></div>")
    zh, tu = aud.get("житель", 0), aud.get("турист", 0)
    atot = zh + tu or 1
    neg, neu, pos = sent.get(-1, 0), sent.get(0, 0), sent.get(1, 0)
    stot = neg + neu + pos or 1

    rv_section = ""
    if rv_total:
        rvpct = rv_done / rv_total * 100
        rsum = sum(rdist.values()) or 1
        rmax = max(rdist.values(), default=1)
        rbars = ""
        for star in (5, 4, 3, 2, 1):
            c = rdist.get(star, 0)
            rbars += (f"<div class=trow><div class=tl>{star}★</div>"
                      f"<div class=tbar><span style='width:{c / rmax * 100:.1f}%'></span></div>"
                      f"<div class=tn>{c} <span class=m>{c / rsum * 100:.0f}%</span></div></div>")
        tur, zhr = rv_aud.get("турист", (0, 0)), rv_aud.get("житель", (0, 0))
        rtmax = max((n for _, n in rv_themes), default=1)
        rtrows = ""
        for tag, n in rv_themes:
            rtrows += (f"<div class=trow><div class=tl>{tag}</div>"
                       f"<div class=tbar><span style='width:{n / rtmax * 100:.1f}%'></span></div>"
                       f"<div class=tn>{n}</div></div>")
        rv_section = (
            "<hr style='border:0;border-top:1px solid #262b36;margin:26px 0;max-width:860px'>"
            "<div class=card id=reviews><h2>Отзывы Яндекс.Карт · «двойное зеркало»</h2><div class=chips>"
            f"<div class=chip>всего <b>{rv_total}</b></div>"
            f"<div class=chip>размечено <b>{rv_done}</b> <span class=m>{rvpct:.0f}%</span></div>"
            f"<div class=chip>средний <b>{rv_avg}★</b></div></div></div>"
            "<div class=card><h2>Средняя оценка: турист vs житель</h2><div class=chips>"
            f"<div class=chip>турист <b>{tur[0]}</b> · ср. <b>{tur[1]}★</b></div>"
            f"<div class=chip>житель <b>{zhr[0]}</b> · ср. <b>{zhr[1]}★</b></div></div></div>"
            f"<div class=card><h2>Распределение оценок</h2>{rbars}</div>"
            f"<div class=card><h2>Темы отзывов (по местам)</h2>{rtrows or '<div class=m>—</div>'}</div>"
        )

    # сквозное меню + иерархия «город → сигнатуры»
    citynames = [c[0] for c in cities]
    rel_by_city = {c[0]: c[3] for c in cities}
    nav = ("<a href='#progress'>прогресс</a> · <a href='#sig'>город×сигнатура</a> · "
           "<a href='#themes'>темы</a> · <a href='#audience'>аудитория</a>"
           + ("· <a href='#reviews'>отзывы</a>" if rv_total else "")
           + " &nbsp;|&nbsp; города: "
           + " · ".join(f"<a href='#c-{i}'>{cn}</a>" for i, cn in enumerate(citynames)))
    hier = ""
    for i, cn in enumerate(citynames):
        hier += (f"<div class=cityblk id='c-{i}'><div class=cityh>{cn} "
                 f"<span class=m>· релевантных {rel_by_city.get(cn, 0)}</span></div>")
        sigs = sig_data.get(cn)
        if sigs:
            smax = max((s[1] for s in sigs), default=1) or 1
            for tg, cnt, av in sigs:
                av = av if av is not None else 0
                hier += (f"<div class=sig><span class=sl>└ {tg}</span>"
                         f"<span class=sbar><span style='width:{cnt / smax * 100:.0f}%'></span></span>"
                         f"<span class=sn><b>{cnt}</b> <span class=m>ср.тон {av}</span></span></div>")
        else:
            hier += "<div class='sig m'>— сигнатуры пока не заданы</div>"
        hier += "</div>"

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    html = (
        "<!doctype html><html lang=ru><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<meta http-equiv='cache-control' content='no-store'>"
        "<title>Практика 2026 — обогащение</title><style>"
        "body{font-family:system-ui,sans-serif;background:#0f1115;color:#e6e6e6;margin:0;padding:24px}"
        "h1{font-size:18px;margin:0 0 4px}.sub{color:#8b93a7;font-size:13px;margin:0 0 18px}"
        ".big{font-size:44px;font-weight:700;color:#7dd3fc}.m{color:#8b93a7;font-size:12px}"
        ".card{max-width:860px;margin:0 0 22px}"
        ".bar{background:#1b2130;border-radius:4px;height:6px;margin-top:4px;overflow:hidden}"
        ".bar>span{display:block;height:100%;background:#7dd3fc}"
        "table{border-collapse:collapse;width:100%;max-width:860px;font-size:14px}"
        "th,td{padding:8px 10px;text-align:right;border-bottom:1px solid #262b36;vertical-align:top}"
        "th:first-child,td:first-child{text-align:left}th{color:#8b93a7;font-weight:600}"
        ".trow{display:flex;align-items:center;gap:10px;max-width:860px;margin:3px 0}"
        ".tl{width:180px;font-size:13px}.tn{width:90px;text-align:right;font-size:13px}"
        ".tbar{flex:1;background:#1b2130;border-radius:4px;height:14px;overflow:hidden}"
        ".tbar>span{display:block;height:100%;background:#86efac}"
        ".chips{display:flex;gap:8px;flex-wrap:wrap}.chip{background:#1b2130;border:1px solid #262b36;"
        "border-radius:8px;padding:8px 12px;font-size:14px}.chip b{color:#7dd3fc}"
        ".neg{color:#fca5a5}.neu{color:#8b93a7}.pos{color:#86efac}"
        "h2{font-size:14px;color:#8b93a7;margin:0 0 8px;font-weight:600}"
        ".nav{font-size:13px;color:#8b93a7;margin:0 0 20px;line-height:1.9}"
        ".nav a{color:#7dd3fc;text-decoration:none}.nav a:hover{text-decoration:underline}"
        ".cityblk{max-width:860px;margin:0 0 12px;border-left:2px solid #262b36;padding-left:12px}"
        ".cityh{font-size:15px;font-weight:600;margin-bottom:4px}"
        ".sig{display:flex;align-items:center;gap:10px;margin:3px 0}"
        ".sl{width:200px;font-size:13px}.sn{width:150px;text-align:right;font-size:13px}"
        ".sbar{flex:1;background:#1b2130;border-radius:4px;height:12px;overflow:hidden}"
        ".sbar>span{display:block;height:100%;background:#c4b5fd}"
        ".foot{color:#5c6473;font-size:12px;margin-top:16px}"
        "</style></head><body>"
        "<h1>Практика 2026 · обогащение реплик (LLM-разметка)</h1>"
        f"<div class=sub>Обновлено {ts} · страница сама перезагружается раз в минуту</div>"
        f"<div class=nav>{nav}</div>"

        f"<div class=card id=progress><div class=big>{pct:.1f}%</div>"
        f"<div class=sub>размечено {done} из {total} реплик</div>{bar(pct)}</div>"

        "<div class=card><div class=chips>"
        f"<div class=chip>релевантных <b>{rel}</b> <span class=m>{relpct:.0f}% от размеченных</span></div>"
        f"<div class=chip>шум <b>{done - rel}</b></div>"
        f"<div class=chip>осталось <b>{total - done}</b></div>"
        "</div></div>"

        f"<div class=card id=sig><h2>Города × сигнатуры (сквозная иерархия)</h2>{hier}</div>"

        "<div class=card><h2>По городам (релевантных / размечено / всего)</h2>"
        "<table><tr><th>Город</th><th>всего</th><th>размечено</th>"
        "<th>релевантных</th><th>туристов</th></tr>"
        f"{crows}</table></div>"

        f"<div class=card id=themes><h2>Тематика релевантных реплик</h2>{trows or '<div class=m>пока нет данных</div>'}</div>"

        "<div class=card id=audience><h2>Аудитория (релевантные)</h2><div class=chips>"
        f"<div class=chip>житель <b>{zh}</b> <span class=m>{zh / atot * 100:.0f}%</span></div>"
        f"<div class=chip>турист <b>{tu}</b> <span class=m>{tu / atot * 100:.0f}%</span></div>"
        "</div></div>"

        "<div class=card><h2>Тональность (релевантные)</h2><div class=chips>"
        f"<div class='chip neg'>негатив <b>{neg}</b> <span class=m>{neg / stot * 100:.0f}%</span></div>"
        f"<div class='chip neu'>нейтрал <b>{neu}</b> <span class=m>{neu / stot * 100:.0f}%</span></div>"
        f"<div class='chip pos'>позитив <b>{pos}</b> <span class=m>{pos / stot * 100:.0f}%</span></div>"
        "</div></div>"

        f"{rv_section}"

        "<div class=foot>Модель: gpt-4o-mini через Polza.AI · дедуп по тексту · "
        "«туристов» — доля туристов среди релевантных по городу.</div>"
        "<script>setTimeout(function(){location.href='praktika-enrich.html?t='+Date.now()},60000)</script>"
        "</body></html>"
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"HTML → {path}  (размечено {done}/{total}, {pct:.1f}%)")


# ─────────────────────────── main ───────────────────────────

def main():
    load_env()  # ДО argparse — чтобы POLZA_MODEL из .env стал default для --model
    ap = argparse.ArgumentParser(description="LLM-обогащение praktika.community_comments")
    ap.add_argument("--stats", action="store_true", help="прогресс разметки в терминал (LLM не нужен)")
    ap.add_argument("--html", help="писать живой HTML-дашборд обогащения в файл (LLM не нужен)")
    ap.add_argument("--limit", type=int, help="сколько УНИКАЛЬНЫХ текстов разметить (метки идут всем дублям)")
    ap.add_argument("--batch-size", type=int, default=20, help="реплик в одном LLM-запросе")
    ap.add_argument("--concurrency", type=int, default=12, help="параллельных LLM-запросов")
    ap.add_argument("--model", default=os.environ.get("POLZA_MODEL", "openai/gpt-4o-mini"),
                    help="модель Polza.AI (provider/model)")
    ap.add_argument("--dry-run", action="store_true", help="прогон без записи в БД")
    ap.add_argument("--show", type=int, default=8, help="строк показать в dry-run на батч")
    ap.add_argument("--source", default="comments", choices=["comments", "reviews"],
                    help="что размечать (reviews — после Яндекс-парсера, пока пусто)")
    args = ap.parse_args()

    # search_path=praktika — стартовый параметр (как в tg_backfill)
    conn = psycopg2.connect(require("DATABASE_URL"),
                            options="-c search_path=praktika,public")
    try:
        if args.html:
            stats_html(conn, args.html)
        elif args.stats:
            reviews_stats(conn) if args.source == "reviews" else stats(conn)
        elif args.source == "reviews":
            run_reviews(conn, args)
        else:
            run(conn, args)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
