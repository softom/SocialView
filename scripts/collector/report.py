#!/usr/bin/env python3
"""
Отчёт «кухни» — HTML-дашборд по нашей схеме: кто что делает и сколько обработал.

Читает БД (read-only), пишет self-contained HTML (стиль как `tg_backfill.stats_html`,
служится живым сервером наравне с praktika.html). Каждая процедура схемы
(«Расширение сети — ETL-петля») показана с числом обработанного.

Запуск:
  python -m collector.report --out ../praktika-kitchen.html
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tg_backfill  # noqa: E402  (load_env/require)


# Города исследования и их слаги-транслит (хардкод). Переключатель городов в дашбордах.
CITIES = [("Суздаль", "suzdal"), ("Скопин", "skopin"), ("Пронск", "pronsk"),
          ("Михайлов", "mihailov"), ("Рыбное", "rybnoe")]


def slug(city: str) -> str:
    """Слаг города по списку CITIES; фолбэк — сам город (как есть)."""
    for name, s in CITIES:
        if name == city:
            return s
    return city


def nav_html(city: str) -> str:
    """Нав-бар переключателя городов + перекрёстная ссылка на граф текущего города."""
    chips = ""
    for name, s in CITIES:
        cls = "chip active" if name == city else "chip"
        chips += f"<a class='{cls}' href='praktika-kitchen-{s}.html'>{name}</a>"
    cross = (f"<a class='chip cross' href='praktika-graph-{slug(city)}.html'>"
             f"🕸 граф города</a>")
    return (f"<nav class=nav><span class=navlbl>Город:</span>{chips}"
            f"<span class=navsep></span>{cross}</nav>")


def fetch_metrics(conn, city: str) -> dict:
    """Все выборки — ОТНОСИТЕЛЬНО города исследования T=city (не глобально)."""
    m: dict = {}
    with conn.cursor() as cur:
        cur.execute("SET search_path TO praktika,public")

        # очередь засева — только job'ы города исследования (collection_jobs.city_hint)
        cur.execute("SELECT status, source, count(*) FROM collection_jobs "
                    "WHERE city_hint=%s GROUP BY 1,2", (city,))
        m["jobs"] = cur.fetchall()

        # всё в рамках T: сообщения/авторы/резиденты/каналы/рёбра/кандидаты города
        cur.execute("""SELECT
            (SELECT count(*) FROM community_comments WHERE city=%(t)s),
            (SELECT count(*) FROM author_geo WHERE city=%(t)s),
            (SELECT count(*) FROM author_geo WHERE city=%(t)s AND weight_rough>=0.9),
            (SELECT count(*) FROM community_geo WHERE city=%(t)s),
            (SELECT count(*) FROM community_edges e
               WHERE e.src_community_id IN
                     (SELECT community_id FROM community_geo WHERE city=%(t)s)),
            (SELECT count(*) FROM (
               SELECT DISTINCT e.dst_ref FROM community_edges e
               WHERE e.src_community_id IN
                     (SELECT community_id FROM community_geo WHERE city=%(t)s)
                 AND NOT EXISTS (SELECT 1 FROM communities co
                     WHERE co.url = replace(replace(e.dst_ref,'tme:',''),'vk:',''))) t)""",
                    {"t": city})
        (m["msgs"], m["authors"], m["residents"], m["cgeo"],
         m["edges"], m["new_cand"]) = cur.fetchone()

        # каналы города T и их веса (для таблицы/топа) + сообщения/авторы на канал
        cur.execute("""SELECT coalesce(co.name,'id'||cg.community_id) AS name,
                   cg.weight_rough, cg.confidence,
                   coalesce(cc.msgs,0), coalesce(cc.authors,0)
            FROM community_geo cg
            JOIN communities co ON co.id = cg.community_id
            LEFT JOIN (SELECT community_id, count(*) msgs,
                              count(DISTINCT author_hash) authors
                       FROM community_comments WHERE city=%(t)s
                       GROUP BY community_id) cc ON cc.community_id = cg.community_id
            WHERE cg.city=%(t)s
            ORDER BY cg.weight_rough DESC NULLS LAST""", {"t": city})
        m["channels"] = cur.fetchall()

        # тип каналов — только каналы города T
        cur.execute("""SELECT coalesce(co.kind,'(пусто)'), count(*)
            FROM communities co
            WHERE co.id IN (SELECT community_id FROM community_geo WHERE city=%s)
            GROUP BY 1 ORDER BY 2 DESC""", (city,))
        m["kind"] = dict(cur.fetchall())
    return m


def _jobs_summary(jobs):
    by_status: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for status, source, n in jobs:
        by_status[status] = by_status.get(status, 0) + n
        by_source[source] = by_source.get(source, 0) + n
    total = sum(by_status.values())
    src = " · ".join(f"{n} {s.upper()[:2]}" for s, n in sorted(by_source.items(), key=lambda x: -x[1]))
    active = total - by_status.get("выработан", 0)
    return total, src, active


def render_html(m: dict, city: str) -> str:
    total_jobs, src, active = _jobs_summary(m["jobs"])
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    def row(step, cls, title, sub, num, numsub=""):
        return (f"<div class='row {cls}'><span class='step'>{step}</span>"
                f"<span class='lbl'><b>{title}</b><small>{sub}</small></span>"
                f"<span class='num'>{num}<small>{numsub}</small></span></div>")

    flow = "".join([
        row("1", "", "Поиск по имени → засеяно", "каналы города в очередь", total_jobs, src),
        row("—", "queue", "Очередь", "статусы job'ов", total_jobs, f"{active} в работе"),
        row("3", "", "Читатель / Сборщик", "сообщений в базе", f"{m['msgs']:,}".replace(",", " "), "реплик"),
        row("4", "", "Разбор — вес автора", "острых резидентов ≥0.9", f"{m['authors']:,}".replace(",", " "),
            f"{m['residents']:,}".replace(",", " ") + " резид."),
        row("5", "", "Оценка — вес канала", "каналов взвешено", m["cgeo"], "записей веса"),
        row("6", "front", "Расширение — новые кандидаты", f"из {m['edges']:,}".replace(",", " ") + " рёбер · ждут сбора",
            f"{m['new_cand']:,}".replace(",", " "), "новых канала"),
        row("▤", "off", "Демон Актуальности", "догон — отложен", "off"),
        row("▤", "off", "Демон Разведки", "snowball — заморожен до пилота", "off"),
    ])

    trs = ""
    for name, w, conf, n, a in m["channels"]:
        ws = f"{float(w):.2f}" if w is not None else "—"
        cf = f"{float(conf):.2f}" if conf is not None else "—"
        trs += (f"<tr><td>{name[:30]}</td><td><b>{ws}</b></td><td>{cf}</td>"
                f"<td>{n:,}</td><td>{a:,}</td></tr>").replace(",", " ")

    kinds = " ".join(f"<span class=kchip>{k} · <b>{v}</b></span>" for k, v in m["kind"].items())

    return f"""<!doctype html><html lang=ru><head><meta charset=utf-8>
<meta name=viewport content='width=device-width,initial-scale=1'>
<meta http-equiv='cache-control' content='no-store'>
<title>Кухня — {city}</title><style>
body{{font-family:system-ui,sans-serif;background:#0f1115;color:#e6e6e6;margin:0;padding:24px}}
h1{{font-size:19px;margin:0 0 2px}}h2{{font-size:14px;color:#8b93a7;margin:22px 0 8px;font-weight:600}}
.sub{{color:#8b93a7;font-size:13px;margin:0 0 16px}}
.flow{{display:flex;flex-direction:column;gap:5px;max-width:720px}}
.row{{display:flex;align-items:center;gap:12px;border:1px solid #262b36;border-radius:10px;padding:9px 14px;background:#151923}}
.lbl{{flex:1 1 auto;min-width:0}}.lbl b{{font-size:14px}}.lbl small{{display:block;color:#8b93a7;font-size:11px;margin-top:1px}}
.num{{flex:none;text-align:right;font-weight:800;font-size:20px;color:#f0a678;line-height:1}}
.num small{{display:block;font-size:10px;font-weight:600;color:#8b93a7;margin-top:2px}}
.step{{flex:none;width:24px;height:24px;border-radius:50%;background:#b8623a;color:#fff;font-size:12px;font-weight:700;display:flex;align-items:center;justify-content:center}}
.queue{{border-color:#b8623a;background:#1e1712}}
.front{{border-color:#2e9e5b;background:#12211a}}.front .num{{color:#86efac}}
.off{{opacity:.6;border-style:dashed}}.off .num{{color:#8b93a7;font-size:14px}}
table{{border-collapse:collapse;width:100%;max-width:720px;font-size:13px}}
th,td{{padding:7px 10px;text-align:right;border-bottom:1px solid #262b36}}
th:first-child,td:first-child,.top{{text-align:left}}th{{color:#8b93a7;font-weight:600;font-size:11px}}
.kchip{{display:inline-block;border:1px solid #262b36;border-radius:999px;padding:4px 12px;font-size:12.5px;margin:0 4px 4px 0}}
.note{{color:#8b93a7;font-size:12px;margin-top:14px;max-width:720px;line-height:1.5;border-top:1px solid #262b36;padding-top:10px}}
.note b{{color:#e6e6e6}}
.nav{{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:0 0 18px}}
.navlbl{{color:#8b93a7;font-size:12px;margin-right:2px}}
.navsep{{flex:none;width:1px;height:20px;background:#262b36;margin:0 6px}}
.chip{{display:inline-block;border:1px solid #262b36;border-radius:999px;padding:5px 13px;font-size:12.5px;color:#c7ccd6;background:#151923;text-decoration:none}}
.chip:hover{{border-color:#3a4150;background:#1b2130}}
.chip.active{{border-color:#b8623a;background:#1e1712;color:#f0a678;font-weight:700}}
.chip.cross{{border-color:#2e9e5b;background:#12211a;color:#86efac}}
.chip.cross:hover{{border-color:#3fbf72}}
</style></head><body>
<h1>Кухня расширения · отчёт по стадиям</h1>
{nav_html(city)}
<div class=sub>Город исследования: <b>{city}</b> · всё считается относительно него · обновлено {ts} · перезагрузка раз в минуту</div>
<h2>По процедурам схемы</h2>
<div class=flow>{flow}</div>
<h2>Каналы города «{city}» — по весу (rough)</h2>
<table><tr><th>Канал</th><th>вес</th><th>conf</th><th>сообщений</th><th>авторов</th></tr>{trs}</table>
<h2>Тип каналов</h2>
<div>{kinds}</div>
<div class=note><b>Как читать:</b> цифры — сколько прошло через каждую процедуру. Демоны выключены → это
<b>разовый пересчёт из уже собранного</b>, не поток. Зелёный блок — что Расширение нашло по ссылкам
и что заберёт сбор при включении догона/разведки. Вес — грубый (`rough_sql_v1`); тонкий (LLM) появится с анализом.</div>
<script>setTimeout(function(){{location.href='praktika-kitchen-{slug(city)}.html?t='+Date.now()}},60000)</script>
</body></html>"""


def main():
    ap = argparse.ArgumentParser(description="HTML-отчёт кухни по стадиям (read-only)")
    ap.add_argument("--city", default="Михайлов", help="город исследования (T); всё считается относительно него")
    ap.add_argument("--out", default=None,
                    help="путь HTML; по умолчанию ../praktika-kitchen-<slug>.html по --city")
    args = ap.parse_args()
    if args.out is None:
        args.out = str(Path(__file__).resolve().parent.parent /
                       f"praktika-kitchen-{slug(args.city)}.html")
    tg_backfill.load_env()
    conn = psycopg2.connect(tg_backfill.require("DATABASE_URL"),
                            options="-c search_path=praktika,public")
    try:
        m = fetch_metrics(conn, args.city)
        html = render_html(m, args.city)
        Path(args.out).write_text(html, encoding="utf-8")
        print(f"HTML → {args.out}  (город {args.city}, сообщений {m['msgs']}, кандидатов {m['new_cand']})")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
