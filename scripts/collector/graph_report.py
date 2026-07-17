#!/usr/bin/env python3
"""
Отчёт «граф сети упоминаний» — HTML-дашборд связей каналов канал→канал (read-only).

По образцу `collector/report.py`: load_env через tg_backfill, psycopg2, self-contained
тёмный HTML, инлайн-SVG (без внешних JS/CDN), auto-refresh раз в минуту, аргумент --out.

Показывает: кто на кого ссылается и насколько это «наш» узел —
  1. Топ рёбер (src-канал name+city → dst_ref, mentions).
  2. Новые кандидаты (dst_ref, которых нет среди наших communities.url) — фронтир расширения.
  3. Узлы по городам (каналов, типы discussion/flat_chat/broadcast, средний вес).
  4. Инлайн-SVG node-link топ-20 связей (узлы по кругу, толщина ребра ∝ mentions).

Запуск:
  python -m collector.graph_report --out ../praktika-graph.html
"""
from __future__ import annotations

import argparse
import html
import math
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
    """Нав-бар переключателя городов + перекрёстная ссылка на отчёт текущего города."""
    chips = ""
    for name, s in CITIES:
        cls = "chip active" if name == city else "chip"
        chips += f"<a class='{cls}' href='praktika-graph-{s}.html'>{_esc(name)}</a>"
    cross = (f"<a class='chip cross' href='praktika-kitchen-{slug(city)}.html'>"
             f"🍳 отчёт города</a>")
    return (f"<nav class=nav><span class=navlbl>Город:</span>{chips}"
            f"<span class=navsep></span>{cross}</nav>")


# «наш ли» dst_ref: тот же критерий, что в report.py — url без префикса tme:/vk:
_OURS = ("EXISTS (SELECT 1 FROM communities co WHERE "
         "co.url = replace(replace(e.dst_ref,'tme:',''),'vk:',''))")


# каналы города исследования T — источники всех рёбер/узлов графа
_SRC_T = "e.src_community_id IN (SELECT community_id FROM community_geo WHERE city=%(t)s)"


def fetch_metrics(conn, city: str) -> dict:
    """Граф ОТНОСИТЕЛЬНО города исследования T=city: рёбра только от каналов T."""
    m: dict = {}
    p = {"t": city}
    with conn.cursor() as cur:
        cur.execute("SET search_path TO praktika,public")

        # 1. Топ рёбер от каналов T по mentions: src (name+city) → dst_ref, тип, наш ли.
        cur.execute(f"""
            SELECT co.id, coalesce(co.name,'id'||co.id) AS name, coalesce(co.city,'—') AS city,
                   e.dst_ref, coalesce(e.dst_type,'—') AS dst_type, e.mentions, {_OURS} AS ours
            FROM community_edges e
            JOIN communities co ON co.id = e.src_community_id
            WHERE {_SRC_T}
            ORDER BY e.mentions DESC NULLS LAST
            LIMIT 30""", p)
        m["edges"] = cur.fetchall()

        # счётчики в рамках T: рёбер от каналов T / кандидатов T (distinct dst_ref не наших)
        cur.execute(f"""SELECT
            (SELECT count(*) FROM community_edges e WHERE {_SRC_T}),
            (SELECT count(*) FROM (
               SELECT DISTINCT e.dst_ref FROM community_edges e
               WHERE {_SRC_T} AND NOT {_OURS}) t)""", p)
        m["total_edges"], m["new_total"] = cur.fetchone()

        # 2. Кандидаты для T — топ-20 по числу ссылающихся (distinct) каналов T.
        cur.execute(f"""
            SELECT e.dst_ref, min(e.dst_type) AS dst_type,
                   count(DISTINCT e.src_community_id) AS refs,
                   sum(e.mentions) AS total_mentions
            FROM community_edges e
            WHERE {_SRC_T} AND NOT {_OURS}
            GROUP BY e.dst_ref
            ORDER BY refs DESC, total_mentions DESC NULLS LAST
            LIMIT 20""", p)
        m["candidates"] = cur.fetchall()

        # 3. Узлы города T — каналы-источники: тип, вес, число исходящих кандидатов.
        cur.execute(f"""
            SELECT coalesce(co.name,'id'||co.id) AS name, coalesce(co.kind,'—') AS kind,
                   cg.weight_rough AS w,
                   count(DISTINCT e.dst_ref) FILTER (WHERE NOT {_OURS}) AS cand_refs
            FROM community_geo cg
            JOIN communities co ON co.id = cg.community_id
            LEFT JOIN community_edges e ON e.src_community_id = cg.community_id
            WHERE cg.city = %(t)s
            GROUP BY co.id, co.name, co.kind, cg.weight_rough
            ORDER BY cand_refs DESC NULLS LAST, w DESC NULLS LAST""", p)
        m["channels"] = cur.fetchall()
    return m


def _esc(s) -> str:
    return html.escape(str(s), quote=True)


def _strip(dst_ref: str) -> str:
    """dst_ref 'vk:66230439' / 'tme:rybnoenet' → короткая метка."""
    for p in ("vk:", "tme:"):
        if dst_ref.startswith(p):
            return dst_ref[len(p):]
    return dst_ref


def render_svg(edges) -> str:
    """Node-link SVG топ-20 связей: узлы по кругу, толщина ребра ∝ mentions.

    Зелёные узлы — наши каналы (src всегда наш), оранжевые — внешние кандидаты (dst не наш).
    """
    top = edges[:20]
    if not top:
        return "<div class=note>Нет рёбер для визуализации.</div>"

    # собрать уникальные узлы в порядке появления
    nodes: dict[str, dict] = {}

    def add(key: str, label: str, ours: bool):
        if key not in nodes:
            nodes[key] = {"label": label, "ours": ours}

    links = []
    for cid, name, city, dst_ref, dst_type, mentions, ours in top:
        s_key = f"c{cid}"
        d_key = f"r{dst_ref}"
        add(s_key, (name or city)[:20], True)          # src — всегда наш канал
        add(d_key, _strip(dst_ref)[:20], bool(ours))   # dst — наш/кандидат
        links.append((s_key, d_key, int(mentions or 0)))

    order = list(nodes.keys())
    n = len(order)
    W, H = 940, 680
    cx, cy = W / 2, H / 2 - 6
    R = min(W, H) / 2 - 120
    pos: dict[str, tuple[float, float]] = {}
    for i, key in enumerate(order):
        ang = 2 * math.pi * i / n - math.pi / 2
        pos[key] = (cx + R * math.cos(ang), cy + R * math.sin(ang))

    mvals = [w for _, _, w in links] or [1]
    lo, hi = min(mvals), max(mvals)
    span = (hi - lo) or 1

    # рёбра (снизу)
    parts = ["<svg viewBox='0 0 {} {}' width='100%' role='img' "
             "xmlns='http://www.w3.org/2000/svg' font-family='system-ui,sans-serif'>".format(W, H)]
    for s_key, d_key, w in links:
        x1, y1 = pos[s_key]
        x2, y2 = pos[d_key]
        width = 1.2 + (w - lo) / span * 6.0
        parts.append(
            f"<line x1='{x1:.1f}' y1='{y1:.1f}' x2='{x2:.1f}' y2='{y2:.1f}' "
            f"stroke='#f0a678' stroke-opacity='0.35' stroke-width='{width:.2f}'>"
            f"<title>{_esc(nodes[s_key]['label'])} → {_esc(nodes[d_key]['label'])}: {w}</title></line>")

    # узлы + подписи (сверху)
    for key in order:
        x, y = pos[key]
        nd = nodes[key]
        fill = "#86efac" if nd["ours"] else "#f0a678"
        parts.append(
            f"<circle cx='{x:.1f}' cy='{y:.1f}' r='7' fill='{fill}' "
            f"stroke='#0f1115' stroke-width='1.5'><title>{_esc(nd['label'])}</title></circle>")
        anchor = "start" if x >= cx else "end"
        dx = 11 if x >= cx else -11
        parts.append(
            f"<text x='{x + dx:.1f}' y='{y + 4:.1f}' text-anchor='{anchor}' "
            f"font-size='11' fill='#c7ccd6'>{_esc(nd['label'])}</text>")

    parts.append("</svg>")
    return "".join(parts)


def render_html(m: dict, city: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    fnum = lambda x: f"{x:,}".replace(",", " ")  # noqa: E731

    svg = render_svg(m["edges"])

    # 1. Топ рёбер
    edge_rows = ""
    for cid, name, ecity, dst_ref, dst_type, mentions, ours in m["edges"]:
        tag = ("<span class=chip-ours>наш</span>" if ours
               else "<span class=chip-new>кандидат</span>")
        edge_rows += (
            f"<tr><td>{_esc(name)}</td><td class=muted>{_esc(ecity)}</td>"
            f"<td class=mono>{_esc(dst_ref)}</td><td class=muted>{_esc(dst_type)}</td>"
            f"<td>{tag}</td><td><b>{fnum(mentions or 0)}</b></td></tr>")

    # 2. Новые кандидаты
    cand_rows = ""
    for dst_ref, dst_type, refs, total_mentions in m["candidates"]:
        cand_rows += (
            f"<tr><td class=mono>{_esc(dst_ref)}</td><td class=muted>{_esc(dst_type or '—')}</td>"
            f"<td><b>{fnum(refs)}</b></td><td class=muted>{fnum(total_mentions or 0)}</td></tr>")

    # 3. Каналы города T (узлы-источники)
    chan_rows = ""
    for name, kind, w, cand_refs in m["channels"]:
        aw = f"{float(w):.2f}" if w is not None else "—"
        chan_rows += (
            f"<tr><td>{_esc(name)}</td><td class=muted>{_esc(kind)}</td>"
            f"<td class=top>{aw}</td><td><b>{fnum(cand_refs)}</b></td></tr>")

    return f"""<!doctype html><html lang=ru><head><meta charset=utf-8>
<meta name=viewport content='width=device-width,initial-scale=1'>
<meta http-equiv='cache-control' content='no-store'>
<title>Граф сети упоминаний — {_esc(city)}</title><style>
body{{font-family:system-ui,sans-serif;background:#0f1115;color:#e6e6e6;margin:0;padding:24px}}
h1{{font-size:19px;margin:0 0 2px}}h2{{font-size:14px;color:#8b93a7;margin:24px 0 8px;font-weight:600}}
.sub{{color:#8b93a7;font-size:13px;margin:0 0 16px}}
.cards{{display:flex;gap:10px;flex-wrap:wrap;margin:0 0 4px}}
.card{{border:1px solid #262b36;border-radius:10px;padding:10px 16px;background:#151923;min-width:140px}}
.card b{{display:block;font-size:24px;font-weight:800;color:#f0a678;line-height:1.1}}
.card.front b{{color:#86efac}}
.card small{{color:#8b93a7;font-size:11px}}
.svgwrap{{border:1px solid #262b36;border-radius:12px;background:#12151c;padding:8px;max-width:960px}}
.legend{{color:#8b93a7;font-size:12px;margin:6px 2px 0;display:flex;gap:18px;flex-wrap:wrap}}
.dot{{display:inline-block;width:10px;height:10px;border-radius:50%;vertical-align:middle;margin-right:5px}}
.dot.o{{background:#86efac}}.dot.n{{background:#f0a678}}
table{{border-collapse:collapse;width:100%;max-width:960px;font-size:13px}}
th,td{{padding:7px 10px;text-align:right;border-bottom:1px solid #262b36}}
th:first-child,td:first-child,.top,td.mono{{text-align:left}}
th{{color:#8b93a7;font-weight:600;font-size:11px}}
.muted{{color:#8b93a7}}.mono{{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;color:#c7ccd6}}
.chip-ours,.chip-new{{display:inline-block;border-radius:999px;padding:2px 9px;font-size:11px;font-weight:600}}
.chip-ours{{background:#12211a;border:1px solid #2e9e5b;color:#86efac}}
.chip-new{{background:#231a12;border:1px solid #b8623a;color:#f0a678}}
.note{{color:#8b93a7;font-size:12px;margin-top:14px;max-width:960px;line-height:1.5;border-top:1px solid #262b36;padding-top:10px}}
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
<h1>Граф сети упоминаний · кто с кем связан</h1>
{nav_html(city)}
<div class=sub>Город исследования: <b>{_esc(city)}</b> · рёбра канал→канал от каналов города · обновлено {ts} · перезагрузка раз в минуту</div>

<div class=cards>
  <div class=card><b>{fnum(m['total_edges'])}</b><small>рёбер от каналов «{_esc(city)}»</small></div>
  <div class="card front"><b>{fnum(m['new_total'])}</b><small>кандидатов для «{_esc(city)}» (фронтир)</small></div>
  <div class=card><b>{fnum(len(m['channels']))}</b><small>каналов города (узлов-источников)</small></div>
</div>

<h2>Топ-20 связей — node-link</h2>
<div class=svgwrap>{svg}</div>
<div class=legend>
  <span><span class='dot o'></span>наш канал</span>
  <span><span class='dot n'></span>внешний кандидат</span>
  <span>толщина линии ∝ числу упоминаний</span>
</div>

<h2>Топ рёбер по упоминаниям</h2>
<table><tr><th>Канал-источник</th><th>город</th><th>ссылается на (dst_ref)</th>
<th>тип</th><th>статус</th><th>упом.</th></tr>{edge_rows}</table>

<h2>Кандидаты для «{_esc(city)}» — фронтир расширения (топ-20 по числу ссылающихся каналов города)</h2>
<table><tr><th>Кандидат (dst_ref)</th><th>тип</th><th>ссылаются каналов</th><th>всего упом.</th></tr>{cand_rows}</table>

<h2>Каналы города «{_esc(city)}» — узлы-источники</h2>
<table><tr><th>Канал</th><th>тип</th><th>вес (rough)</th><th>кандидатов исходящих</th></tr>{chan_rows}</table>

<div class=note><b>Как читать:</b> рёбра — это упоминания одного канала другим (кто на кого ссылается).
<b>Зелёные</b> узлы уже наши, <b>оранжевые</b> — внешние кандидаты, которых нет среди
communities.url; они и есть фронтир расширения сети. Кандидат, на который ссылается много
наших каналов, — сильный сигнал «взять в сбор». Вес — грубый (`rough_sql_v1`); тонкий (LLM) появится с анализом.</div>
<script>setTimeout(function(){{location.href='praktika-graph-{slug(city)}.html?t='+Date.now()}},60000)</script>
</body></html>"""


def main():
    ap = argparse.ArgumentParser(description="HTML-отчёт графа сети упоминаний (read-only)")
    ap.add_argument("--city", default="Михайлов", help="город исследования (T); граф строится относительно него")
    ap.add_argument("--out", default=None,
                    help="путь HTML; по умолчанию ../praktika-graph-<slug>.html по --city")
    args = ap.parse_args()
    if args.out is None:
        args.out = str(Path(__file__).resolve().parent.parent /
                       f"praktika-graph-{slug(args.city)}.html")
    tg_backfill.load_env()
    conn = psycopg2.connect(tg_backfill.require("DATABASE_URL"),
                            options="-c search_path=praktika,public")
    try:
        m = fetch_metrics(conn, args.city)
        html_out = render_html(m, args.city)
        Path(args.out).write_text(html_out, encoding="utf-8")
        print(f"HTML → {args.out}  (город {args.city}, рёбер {m['total_edges']}, кандидатов {m['new_total']})")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
