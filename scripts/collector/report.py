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


def fetch_metrics(conn) -> dict:
    m: dict = {}
    with conn.cursor() as cur:
        cur.execute("SET search_path TO praktika,public")

        cur.execute("SELECT status, source, count(*) FROM collection_jobs GROUP BY 1,2")
        m["jobs"] = cur.fetchall()

        cur.execute("""SELECT
            (SELECT count(*) FROM community_comments),
            (SELECT count(*) FROM authors),
            (SELECT count(*) FROM author_geo WHERE weight_rough>=0.9),
            (SELECT count(*) FROM community_geo),
            (SELECT count(*) FROM community_edges),
            (SELECT count(*) FROM (
               SELECT DISTINCT dst_ref FROM community_edges e
               WHERE NOT EXISTS (SELECT 1 FROM communities co
                   WHERE co.url = replace(replace(e.dst_ref,'tme:',''),'vk:',''))) t)""")
        (m["msgs"], m["authors"], m["residents"], m["cgeo"],
         m["edges"], m["new_cand"]) = cur.fetchone()

        cur.execute("""SELECT city, count(*), count(DISTINCT author_hash), count(DISTINCT community_id)
                       FROM community_comments GROUP BY city ORDER BY 2 DESC""")
        m["cities"] = cur.fetchall()

        cur.execute("SELECT coalesce(kind,'(пусто)'), count(*) FROM communities GROUP BY 1 ORDER BY 2 DESC")
        m["kind"] = dict(cur.fetchall())

        # топ-канал по весу на город
        cur.execute("""SELECT city, name, w FROM (
              SELECT cg.city, coalesce(co.name,'id'||cg.community_id) name, cg.weight_rough w,
                     row_number() OVER (PARTITION BY cg.city ORDER BY cg.weight_rough DESC) rn
              FROM community_geo cg JOIN communities co ON co.id=cg.community_id
              WHERE cg.weight_rough>0) s WHERE rn=1""")
        m["top"] = {c: (n, w) for c, n, w in cur.fetchall()}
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


def render_html(m: dict) -> str:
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
    for city, n, a, co in m["cities"]:
        tn, tw = m["top"].get(city, ("—", None))
        top = f"{tn[:22]} ({tw:.2f})" if tw is not None else "—"
        trs += (f"<tr><td>{city}</td><td><b>{n:,}</b></td><td>{a:,}</td>"
                f"<td>{co}</td><td class=top>{top}</td></tr>").replace(",", " ")

    kinds = " ".join(f"<span class=kchip>{k} · <b>{v}</b></span>" for k, v in m["kind"].items())

    return f"""<!doctype html><html lang=ru><head><meta charset=utf-8>
<meta name=viewport content='width=device-width,initial-scale=1'>
<meta http-equiv='cache-control' content='no-store'>
<title>Кухня — отчёт по стадиям</title><style>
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
</style></head><body>
<h1>Кухня расширения · отчёт по стадиям</h1>
<div class=sub>Кто что делает и сколько обработал · обновлено {ts} · перезагрузка раз в минуту</div>
<h2>По процедурам схемы</h2>
<div class=flow>{flow}</div>
<h2>Кто сколько обработал — по городам</h2>
<table><tr><th>Город</th><th>сообщений</th><th>авторов</th><th>каналов</th><th>топ-канал (вес)</th></tr>{trs}</table>
<h2>Тип каналов</h2>
<div>{kinds}</div>
<div class=note><b>Как читать:</b> цифры — сколько прошло через каждую процедуру. Демоны выключены → это
<b>разовый пересчёт из уже собранного</b>, не поток. Зелёный блок — что Расширение нашло по ссылкам
и что заберёт сбор при включении догона/разведки. Вес — грубый (`rough_sql_v1`); тонкий (LLM) появится с анализом.</div>
<script>setTimeout(function(){{location.href='praktika-kitchen.html?t='+Date.now()}},60000)</script>
</body></html>"""


def main():
    ap = argparse.ArgumentParser(description="HTML-отчёт кухни по стадиям (read-only)")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "praktika-kitchen.html"))
    args = ap.parse_args()
    tg_backfill.load_env()
    conn = psycopg2.connect(tg_backfill.require("DATABASE_URL"),
                            options="-c search_path=praktika,public")
    try:
        m = fetch_metrics(conn)
        html = render_html(m)
        Path(args.out).write_text(html, encoding="utf-8")
        print(f"HTML → {args.out}  (сообщений {m['msgs']}, кандидатов {m['new_cand']})")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
