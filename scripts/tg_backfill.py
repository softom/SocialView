#!/usr/bin/env python3
"""
Практика 2026 — backfill комментариев из Telegram.

Переиспользует user-аккаунт/реквизиты проекта ЗПР (Telethon, MTProto — НЕ бот).
Тянет историю публичных городских чатов/обсуждений и пишет реплики в
`community_comments` с метаданными (дата · город · источник). Тематика/аудитория/
мотивация — отдельный enrichment-пасс (enrich.py), здесь НЕ заполняются.

Идемпотентно: повторный запуск не дублирует (ON CONFLICT по source_msg_id).

Чаты задаются папками Telegram — по папке на город (см. city_folders.json):
  {"Практика-Суздаль": "Суздаль", "Практика-Рыбное": "Рыбное", "Практика-Михайлов": "Михайлов"}
Кинул чат в папку в самом Telegram — он подхватится при следующем --backfill.

Использование:
  python tg_backfill.py --list-folders                 # показать папки и чаты
  python tg_backfill.py --backfill --days 1095          # ~3 года (Михайлов)
  python tg_backfill.py --backfill --since 2024-01-01   # с даты
  python tg_backfill.py --backfill --city Суздаль --days 365
"""
import argparse
import asyncio
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg2
import psycopg2.extras
from telethon import TelegramClient, functions
from telethon.errors import FloodWaitError, SessionPasswordNeededError

SOURCE = "telegram"
HERE = Path(__file__).resolve().parent

# Консоль Windows часто cp1252 — форсим UTF-8, чтобы print с кириллицей не падал.
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

# .env грузим сами (без зависимости python-dotenv). Реквизиты — лениво в main():
#   --discover / --list-folders работают без DATABASE_URL (БД нужна только для --backfill).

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
        sys.exit(f"[!] Не задан {key}. Впиши значение в scripts/.env (из реквизитов ЗПР).")
    return v


def build_proxy():
    """TG_PROXY=host:port (socks5) — для серверов без прямого доступа к Telegram (RU)."""
    p = os.environ.get("TG_PROXY", "").replace("socks5://", "").strip()
    if not p:
        return None
    host, port = p.split(":")
    return ("socks5", host, int(port))  # нужен python-socks[asyncio]


def load_city_folders(path: str | None) -> dict[str, str]:
    p = Path(path) if path else HERE / "city_folders.json"
    return json.loads(p.read_text(encoding="utf-8"))


def author_hash(sender_id) -> str | None:
    if sender_id is None:
        return None
    salt = os.environ.get("HASH_SALT", "praktika2026")
    return hashlib.sha256(f"{salt}:{sender_id}".encode()).hexdigest()[:32]


async def resolve_folders(client, wanted: set[str]):
    """Вернёт {folder_title: [entity, ...]} по папкам Telegram."""
    res = await client(functions.messages.GetDialogFiltersRequest())
    filters = getattr(res, "filters", res)
    out: dict[str, list] = {}
    for f in filters:
        title = getattr(f, "title", None)
        # В новых слоях title — TextWithEntities; берём .text
        title = getattr(title, "text", title)
        if not title or (wanted and title not in wanted):
            continue
        entities = []
        for peer in getattr(f, "include_peers", []) or []:
            try:
                entities.append(await client.get_entity(peer))
            except Exception as e:
                print(f"  ! не резолвлю peer в «{title}»: {e}", file=sys.stderr)
        out[title] = entities
    return out


def upsert_community(cur, city, entity) -> int:
    username = getattr(entity, "username", None)
    url = username or f"tg:{entity.id}"
    name = getattr(entity, "title", None) or username
    members = getattr(entity, "participants_count", None)
    cur.execute(
        """INSERT INTO communities (city, source, name, url, members)
           VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT (source, url) DO UPDATE
             SET name=EXCLUDED.name, members=COALESCE(EXCLUDED.members, communities.members)
           RETURNING id""",
        (city, SOURCE, name, url, members),
    )
    return cur.fetchone()[0]


def insert_comment(cur, community_id, city, msg) -> bool:
    text = msg.message
    if not text or not text.strip():
        return False  # медиа-без-текста пропускаем (голос — в тексте)
    cur.execute(
        """INSERT INTO community_comments
             (community_id, source_msg_id, city, source, created_at,
              author_hash, reply_to_msg, text)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (source, community_id, source_msg_id) DO NOTHING""",
        (community_id, str(msg.id), city, SOURCE, msg.date,
         author_hash(msg.sender_id),
         str(msg.reply_to_msg_id) if msg.reply_to_msg_id else None,
         text),
    )
    return cur.rowcount > 0


async def gather_targets(client, folders_map, chats_arg, city_arg):
    """Список (city, entity): из явных --chats (+--city) ИЛИ из папок Telegram."""
    targets = []
    if chats_arg:
        if not city_arg:
            sys.exit("[!] --chats требует --city <Город>.")
        for h in chats_arg.split(","):
            h = h.strip()
            if not h:
                continue
            try:
                if h.startswith("linked:"):  # привязанное обсуждение канала (комментарии)
                    ent = await client.get_entity(h[7:])
                    full = await client(functions.channels.GetFullChannelRequest(ent))
                    lid = getattr(full.full_chat, "linked_chat_id", None)
                    le = next((c for c in full.chats if c.id == lid), None) if lid else None
                    if le:
                        targets.append((city_arg, le))
                    else:
                        print(f"  ! {h}: нет привязанного обсуждения", file=sys.stderr)
                else:
                    targets.append((city_arg, await client.get_entity(h)))
            except Exception as e:
                print(f"  ! {h}: не резолвится — {e}", file=sys.stderr)
    else:
        wanted = {f for f, c in folders_map.items() if not city_arg or c == city_arg}
        for folder, entities in (await resolve_folders(client, wanted)).items():
            for ent in entities:
                targets.append((folders_map[folder], ent))
    return targets


async def backfill(client, conn, targets, since, keyword=None):
    total_new = 0
    for city, ent in targets:
        title = getattr(ent, "title", getattr(ent, "username", ent.id))
        with conn.cursor() as cur:
            community_id = upsert_community(cur, city, ent)
        conn.commit()
        new_here = 0
        try:
            # keyword → серверный поиск ВНУТРИ сообщества (mention-mining); None → полная история
            async for msg in client.iter_messages(ent, search=keyword, offset_date=None):
                if msg.date < since:
                    break
                with conn.cursor() as cur:
                    if insert_comment(cur, community_id, city, msg):
                        new_here += 1
                if new_here % 200 == 0 and new_here:
                    conn.commit()
            conn.commit()
        except FloodWaitError as e:
            conn.commit()
            print(f"  ! FloodWait {e.seconds}s на «{title}» — жду", file=sys.stderr)
            await asyncio.sleep(e.seconds + 1)
        print(f"  [{city}] {title}: +{new_here} новых реплик")
        total_new += new_here
        await asyncio.sleep(1)  # мягко к лимитам
    print(f"\nИтого добавлено: {total_new}")


async def list_folders(client, folders_map):
    resolved = await resolve_folders(client, set(folders_map))
    for folder, entities in resolved.items():
        print(f"\n[{folder} → {folders_map.get(folder,'?')}]")
        for e in entities:
            print(f"  - {getattr(e,'title',getattr(e,'username',e.id))} (id={e.id})")


# Шаблоны запросов для discovery. {c} = название города.
SEARCH_PATTERNS = [
    "{c}", "Подслушано {c}", "Подслушано у {c}", "Чёрный список {c}",
    "Типичный {c}", "{c} чат", "{c} новости", "{c} онлайн", "Афиша {c}",
]


def chat_kind(e) -> str:
    if getattr(e, "megagroup", False):
        return "чат/супергруппа"   # ← здесь живут комментарии жителей
    if getattr(e, "broadcast", False):
        return "канал"             # broadcast: голос — в linked-обсуждении
    return "группа"


async def discover(client, cities):
    """Ищет кандидат-сообщества по городам, печатает и пишет discovered_candidates.json."""
    seen: dict[int, dict] = {}
    for city in cities:
        for pat in SEARCH_PATTERNS:
            q = pat.format(c=city)
            try:
                res = await client(functions.contacts.SearchRequest(q=q, limit=20))
            except FloodWaitError as e:
                print(f"  ! FloodWait {e.seconds}s на «{q}» — жду", file=sys.stderr)
                await asyncio.sleep(e.seconds + 1)
                continue
            for ch in res.chats:
                if ch.id in seen:
                    seen[ch.id]["hits"].append(q)
                    continue
                seen[ch.id] = {
                    "city": city, "id": ch.id,
                    "title": getattr(ch, "title", None),
                    "username": getattr(ch, "username", None),
                    "kind": chat_kind(ch),
                    "members": getattr(ch, "participants_count", None),
                    "hits": [q],
                }
            await asyncio.sleep(1)
    rows = sorted(seen.values(), key=lambda r: (r["members"] or 0), reverse=True)
    for city in cities:
        print(f"\n=== {city} ===")
        for r in (x for x in rows if x["city"] == city):
            u = f"@{r['username']}" if r["username"] else f"(id={r['id']})"
            m = r["members"] if r["members"] is not None else "?"
            print(f"  [{r['kind']:<16}] {str(m):>7}  {u}  {r['title']}")
    out = HERE / "discovered_candidates.json"
    out.write_text(
        json.dumps([{k: v for k, v in r.items() if k != "hits"} for r in rows],
                   ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nСохранено: {out}")
    print("Проверь список и раскидай нужные по папкам Telegram (Практика-<Город>).")


async def find_terms(client, terms):
    """Сырой поиск сообществ по произвольным терминам (для родительских/travel-пабликов)."""
    seen = {}
    for q in terms:
        q = q.strip()
        if not q:
            continue
        try:
            res = await client(functions.contacts.SearchRequest(q=q, limit=25))
        except FloodWaitError as e:
            print(f"  ! FloodWait {e.seconds}s на «{q}»", file=sys.stderr)
            await asyncio.sleep(e.seconds + 1)
            continue
        for ch in res.chats:
            if ch.id in seen:
                seen[ch.id]["q"].add(q)
                continue
            seen[ch.id] = {"q": {q}, "title": getattr(ch, "title", None),
                           "username": getattr(ch, "username", None),
                           "kind": chat_kind(ch), "members": getattr(ch, "participants_count", None)}
        await asyncio.sleep(1)
    for r in sorted(seen.values(), key=lambda x: (x["members"] or 0), reverse=True):
        u = f"@{r['username']}" if r["username"] else "(no username)"
        m = r["members"] if r["members"] is not None else "?"
        print(f"  [{r['kind']:<16}] {str(m):>7}  {u}  {r['title']}")


def _state_path():
    """Файл для phone_code_hash между шагами логина — рядом с session (вне Dropbox)."""
    sess = os.environ.get("TG_SESSION", str(HERE / ".tg_session"))
    return Path(sess).with_suffix(".login_state.json")


async def login(client, phone, code, password):
    """Двухшаговый логин: сначала --login --phone (придёт код), потом --login --code <код>."""
    await client.connect()
    if await client.is_user_authorized():
        me = await client.get_me()
        print(f"✓ Уже авторизован как {getattr(me,'first_name','')} (@{getattr(me,'username',None)}).")
        return
    st = _state_path()
    if not code:
        if not phone:
            sys.exit("[!] Нужен --phone +7XXXXXXXXXX для запроса кода.")
        sent = await client.send_code_request(phone)
        st.write_text(json.dumps({"phone": phone, "hash": sent.phone_code_hash}), encoding="utf-8")
        print("Код отправлен в Telegram (сервисный чат «Telegram»).")
        print("Шаг 2: python tg_backfill.py --login --code <КОД>  (+ --password <2FA> если включён)")
        return
    data = json.loads(st.read_text(encoding="utf-8")) if st.exists() else {}
    phone = phone or data.get("phone")
    try:
        await client.sign_in(phone=phone, code=str(code), phone_code_hash=data.get("hash"))
    except SessionPasswordNeededError:
        if not password:
            print("[!] На аккаунте включён 2FA. Повтори тот же шаг с --password <ПАРОЛЬ>.")
            return
        await client.sign_in(password=password)
    me = await client.get_me()
    print(f"✓ Авторизован как {getattr(me,'first_name','')} (@{getattr(me,'username',None)}). Сессия сохранена.")
    try:
        st.unlink()
    except OSError:
        pass


async def inspect(client, handles):
    """Печатает описание + свежие сообщения — чтобы отличить наш город от тёзки."""
    for h in handles:
        h = h.strip()
        if not h:
            continue
        try:
            ent = await client.get_entity(h)
        except Exception as e:
            print(f"\n{h}: не резолвится — {e}")
            continue
        title = getattr(ent, "title", getattr(ent, "username", h))
        about = ""
        try:
            full = await client(functions.channels.GetFullChannelRequest(ent))
            about = (full.full_chat.about or "").replace("\n", " ")
        except Exception:
            pass
        print(f"\n=== {h} — {title} (id={ent.id}) ===")
        if about:
            print(f"  описание: {about[:280]}")
        n = 0
        async for m in client.iter_messages(ent, limit=6):
            if m.message:
                print(f"  · {m.date:%Y-%m-%d} {m.message.replace(chr(10),' ')[:110]}")
                n += 1
        if n == 0:
            print("  (свежих текстовых сообщений нет)")
        await asyncio.sleep(1)


# Население (перепись ~2021) — для нормировки «жизни» на 1000 жителей.
POP = {"Суздаль": 9400, "Рыбное": 19000, "Михайлов": 9900, "Скопин": 26700, "Пронск": 3700}


def _month_range(a, b):
    y, m = map(int, a.split("-")); y2, m2 = map(int, b.split("-"))
    out = []
    while (y, m) <= (y2, m2):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m = 1; y += 1
    return out


def stats(conn):
    """Мини-UI: количественные показатели «жизни» по городам."""
    cur = conn.cursor()
    cur.execute("SET search_path TO praktika,public")
    cur.execute("""
        SELECT city, count(*) n, count(DISTINCT author_hash) authors,
               count(DISTINCT community_id) comms, min(created_at)::date, max(created_at)::date,
               count(*) FILTER (WHERE created_at > now() - interval '30 days') last30
        FROM community_comments GROUP BY city ORDER BY n DESC""")
    rows = cur.fetchall()
    print("=" * 78)
    print("ПОКАЗАТЕЛИ АКТИВНОСТИ («жизнь») ПО ГОРОДАМ")
    print("=" * 78)
    print(f"{'ГОРОД':<10}{'реплик':>8}{'авторов':>9}{'сообщ':>7}{'на 1000 жит':>13}{'30 дней':>9}")
    print("-" * 78)
    for city, n, a, co, dmin, dmax, l30 in rows:
        per_k = f"{n / POP[city] * 1000:.0f}" if city in POP else "—"
        print(f"{city:<10}{n:>8}{a:>9}{co:>7}{per_k:>13}{l30:>9}   {dmin}…{dmax}")
    print("\nПОМЕСЯЧНАЯ ДИНАМИКА (реплик/мес — «пульс» города):")
    cur.execute("""SELECT city, to_char(date_trunc('month',created_at),'YYYY-MM') ym, count(*)
                   FROM community_comments GROUP BY 1,2""")
    data = {}
    for city, ym, c in cur.fetchall():
        data.setdefault(city, {})[ym] = c
    blocks = "▁▂▃▄▅▆▇█"
    for city in sorted(data, key=lambda c: -sum(data[c].values())):
        months = _month_range(min(data[city]), max(data[city]))
        vals = [data[city].get(m, 0) for m in months]
        mx = max(vals) or 1
        spark = "".join(blocks[min(7, v * 7 // mx)] for v in vals)
        print(f"  {city:<10} {months[0]}→{months[-1]}  {spark}  (пик {mx}/мес)")
    print("\n(на 1000 жителей — грубо: у Рыбного/Михайлова часть данных — упоминания в обл. пабликах)")
    cur.close()


def stats_html(conn, path):
    """Живой HTML-дашборд прогресса (auto-refresh 60s)."""
    cur = conn.cursor()
    cur.execute("SET search_path TO praktika,public")
    cur.execute("""SELECT city,count(*) n,count(DISTINCT author_hash) a,count(DISTINCT community_id) co,
                   min(created_at)::date,max(created_at)::date,
                   count(*) FILTER (WHERE created_at>now()-interval '30 days') l30
                   FROM community_comments GROUP BY city ORDER BY n DESC""")
    rows = cur.fetchall()
    total = sum(r[1] for r in rows)
    cur.execute("""SELECT city,to_char(date_trunc('month',created_at),'YYYY-MM'),count(*)
                   FROM community_comments GROUP BY 1,2""")
    data = {}
    for c, ym, k in cur.fetchall():
        data.setdefault(c, {})[ym] = k
    blocks = "▁▂▃▄▅▆▇█"
    trs = ""
    for city, n, a, co, dmin, dmax, l30 in rows:
        perk = f"{n / POP[city] * 1000:.0f}" if city in POP else "—"
        sp = ""
        if city in data:
            ms = _month_range(min(data[city]), max(data[city]))
            vs = [data[city].get(m, 0) for m in ms]
            mx = max(vs) or 1
            sp = "".join(blocks[min(7, v * 7 // mx)] for v in vs)
        trs += (f"<tr><td>{city}</td><td>{n}</td><td>{a}</td><td>{co}</td>"
                f"<td>{perk}</td><td>{l30}</td><td class=sp>{sp}</td><td class=dt>{dmin}…{dmax}</td></tr>")
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    html = (
        "<!doctype html><html lang=ru><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<meta http-equiv='cache-control' content='no-store'>"
        "<title>Практика 2026 — прогресс сбора</title><style>"
        "body{font-family:system-ui,sans-serif;background:#0f1115;color:#e6e6e6;margin:0;padding:24px}"
        "h1{font-size:18px;margin:0 0 4px}.sub{color:#8b93a7;font-size:13px;margin:0 0 18px}"
        ".big{font-size:44px;font-weight:700;color:#7dd3fc}"
        "table{border-collapse:collapse;width:100%;max-width:840px;font-size:14px}"
        "th,td{padding:8px 10px;text-align:right;border-bottom:1px solid #262b36}"
        "th:first-child,td:first-child{text-align:left}th{color:#8b93a7;font-weight:600}"
        ".sp{font-family:monospace;letter-spacing:1px;color:#86efac;font-size:16px}"
        ".dt{color:#8b93a7;font-family:monospace;font-size:12px}.foot{color:#5c6473;font-size:12px;margin-top:16px}"
        "</style></head><body>"
        "<h1>Практика 2026 · сбор комментариев (Telegram)</h1>"
        "<div style='margin:0 0 12px'><a href='praktika-enrich.html' "
        "style='color:#7dd3fc;text-decoration:none;font-size:14px'>→ Дашборд обогащения (enrich)</a></div>"
        f"<div class=sub>Обновлено {ts} · страница сама перезагружается раз в минуту</div>"
        f"<div class=big>{total}</div><div class=sub>всего реплик в базе</div>"
        "<table><tr><th>Город</th><th>реплик</th><th>авторов</th><th>сообществ</th>"
        "<th>на 1000&nbsp;жит</th><th>30&nbsp;дней</th><th>пульс&nbsp;(по&nbsp;мес.)</th><th>период</th></tr>"
        f"{trs}</table>"
        "<div class=foot>Источник: Telegram, backfill 5 лет. «На 1000 жит» — грубо "
        "(у Рыбного/Михайлова часть — упоминания в обл. пабликах).</div>"
        "<script>setTimeout(function(){location.href='praktika.html?t='+Date.now()},60000)</script>"
        "</body></html>"
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"HTML → {path}  (total={total})")
    cur.close()


async def linked(client, handles):
    """Находит привязанную группу-обсуждение канала (там комментарии читателей = много авторов)."""
    for h in handles:
        h = h.strip()
        if not h:
            continue
        try:
            ent = await client.get_entity(h)
            full = await client(functions.channels.GetFullChannelRequest(ent))
            lid = getattr(full.full_chat, "linked_chat_id", None)
            if not lid:
                print(f"  {h}: обсуждение ВЫКЛ (комментариев нет)")
                continue
            le = next((c for c in full.chats if c.id == lid), None)
            un = getattr(le, "username", None)
            memb = getattr(le, "participants_count", "?")
            tgt = f"@{un}" if un else f"id={lid}"
            print(f"  {h}: обсуждение → {tgt}  «{getattr(le,'title','?')}»  участников {memb}")
        except Exception as e:
            print(f"  {h}: err {str(e)[:80]}")
        await asyncio.sleep(1)


def parse_since(args) -> datetime:
    if args.since:
        return datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - timedelta(days=args.days)


async def main():
    ap = argparse.ArgumentParser(description="Telegram backfill → community_comments")
    ap.add_argument("--login", action="store_true", help="авторизация номера (двухшаговая)")
    ap.add_argument("--phone", help="+7XXXXXXXXXX для --login (шаг 1)")
    ap.add_argument("--code", help="код из Telegram для --login (шаг 2)")
    ap.add_argument("--password", help="2FA-пароль, если включён")
    ap.add_argument("--inspect", help="проверить @handle[,@handle...] — описание + свежие посты")
    ap.add_argument("--discover", action="store_true", help="искать кандидат-паблики по городам")
    ap.add_argument("--find", help="сырой поиск сообществ по произвольным терминам term1,term2 (родительские/travel)")
    ap.add_argument("--linked", help="найти привязанные группы-обсуждения каналов @a,@b (там комментарии)")
    ap.add_argument("--list-folders", action="store_true")
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--init-db", dest="init_db", action="store_true", help="применить schema.sql (praktika.*)")
    ap.add_argument("--stats", action="store_true", help="мини-UI: показатели «жизни» по городам")
    ap.add_argument("--html", help="писать дашборд в HTML-файл (с --stats)")
    ap.add_argument("--days", type=int, default=1825, help="глубина окна, дней (по умолч. ~5 лет — динамика девелопмента/туризма медленная)")
    ap.add_argument("--since", help="дата начала YYYY-MM-DD (приоритет над --days)")
    ap.add_argument("--city", help="город: фильтр папок ИЛИ метка для --chats")
    ap.add_argument("--chats", help="явный список @handle[,@handle] для backfill (вместо папок; нужен --city)")
    ap.add_argument("--keyword", help="mention-mining: брать только сообщения с этим словом (search внутри сообщества)")
    ap.add_argument("--map", help="путь к city_folders.json")
    args = ap.parse_args()

    load_env()

    if args.init_db:  # применяем схему — Telegram не нужен
        c = psycopg2.connect(require("DATABASE_URL"))
        with c.cursor() as cur:
            cur.execute((HERE / "schema.sql").read_text(encoding="utf-8"))
        c.commit()
        c.close()
        print("✓ Схема praktika.* применена.")
        return

    if args.stats:  # мини-UI — Telegram не нужен
        conn = psycopg2.connect(require("DATABASE_URL"))
        if args.html:
            stats_html(conn, args.html)
        else:
            stats(conn)
        conn.close()
        return

    folders_map = load_city_folders(args.map)
    api_id  = int(require("TG_USER_API_ID"))
    api_hash = require("TG_USER_API_HASH")
    session = os.environ.get("TG_SESSION", str(HERE / ".tg_session"))

    conn = None
    client = TelegramClient(session, api_id, api_hash, proxy=build_proxy())
    try:
        if args.login:
            await login(client, args.phone, args.code, args.password)
        else:
            await client.connect()
            if not await client.is_user_authorized():
                sys.exit("[!] Сессия не авторизована. Сначала: python tg_backfill.py --login --phone +7XXXXXXXXXX")
            if args.inspect:
                await inspect(client, args.inspect.split(","))
            elif args.find:
                await find_terms(client, args.find.split(","))
            elif args.linked:
                await linked(client, args.linked.split(","))
            elif args.discover:
                await discover(client, sorted(set(folders_map.values())))
            elif args.list_folders:
                await list_folders(client, folders_map)
            elif args.backfill:
                # search_path=praktika — стартовый параметр (работает и через pooler)
                conn = psycopg2.connect(require("DATABASE_URL"),
                                        options="-c search_path=praktika,public")
                since = parse_since(args)
                targets = await gather_targets(client, folders_map, args.chats, args.city)
                if not targets:
                    sys.exit("[!] Нет целей: наполни папки Telegram или задай --chats @a,@b --city <Город>.")
                kw = f", ключ='{args.keyword}'" if args.keyword else ""
                print(f"Окно backfill: с {since:%Y-%m-%d} по now; целей: {len(targets)}{kw}")
                await backfill(client, conn, targets, since, args.keyword)
            else:
                ap.print_help()
    finally:
        await client.disconnect()
        if conn:
            conn.close()


if __name__ == "__main__":
    asyncio.run(main())
