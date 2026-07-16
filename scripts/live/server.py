#!/usr/bin/env python3
# Лёгкий live-OLAP без внешних зависимостей (stdlib http.server + psycopg2).
# Отдаёт наш куб (cube_live.html) и агрегаты жительского корпуса вживую из БД praktika
# с осью «время». Слушает 127.0.0.1:8600, за Caddy handle_path /live*.
#
# 2026-07-14 · КП-UI: аддитивно добавлены роуты копипаст-панели (выбор пабликов + прогресс discovery).
#   Новое: GET /api/cp/{candidates,progress,whoami}, POST /api/cp/decide, страница /cp (cp_admin.html).
#   Куб-роуты не тронуты. Схему БД НЕ альтерим (только UPDATE publics.sel_status).
#   Auth write (§5б постановки, поддержаны ОБА варианта):
#     - CP_WRITE_TOKEN задан → требуем заголовок X-CP-Token (публичный режим за Caddy; IP игнорируем);
#     - CP_WRITE_TOKEN пуст   → пускаем только localhost (режим «только SSH-туннель», без публичного роута).
#   Каждый write → строка в таблицу praktika.cp_audit В ТОЙ ЖЕ ТРАНЗАКЦИИ, что и UPDATE
#     (контракт Фундамента: migrations/2026-07-13c_cp_audit.sql; НЕ файл — решение зафиксировано в Шине §9).
#   Локальный тест без БД: CP_DEMO=1 (+ можно CP_BASE/CP_ENV/CP_PORT override).
import json, time, threading, collections, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import psycopg2
import psycopg2.extras

BASE = os.environ.get("CP_BASE", "/opt/cube-app")
ENV  = os.environ.get("CP_ENV", "/opt/praktika/.env")
PORT = int(os.environ.get("CP_PORT", "8600"))
TTL  = 600
DEMO = os.environ.get("CP_DEMO") == "1"
ACTOR = os.environ.get("CP_UI_ACTOR", "artem")  # личность за auth; клик за туннелем/токеном = разрешение Артёма
LOCAL_HOSTS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
_lock = threading.Lock()
_cache = {"t": 0.0, "res": None}


def db_url():
    for line in open(ENV, encoding="utf-8"):
        line = line.strip()
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL не найден")


def env_get(key):
    """Значение key из ENV-файла (для CP_WRITE_TOKEN и т.п.); приоритет — os.environ."""
    if os.environ.get(key):
        return os.environ[key]
    try:
        for line in open(ENV, encoding="utf-8"):
            line = line.strip()
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return None


# ======================= КУБ (существующее, не трогаем) =======================
def fetch_residents():
    conn = psycopg2.connect(db_url()); cur = conn.cursor()
    cur.execute("SET search_path TO praktika, public;")
    cur.execute("""
        SELECT json_agg(row_to_json(t)) FROM (
          SELECT city, tag, coalesce(audience,'—') aud,
            to_char(created_at,'YYYY-MM') ym,
            count(*) n, round(sum(sentiment)::numeric,3) ssum,
            count(sentiment) sn, count(*) FILTER (WHERE sentiment<-0.1) neg
          FROM community_comments, unnest(theme_tags) tag
          WHERE source='telegram' AND tag<>'прочее' AND created_at IS NOT NULL
          GROUP BY city, tag, coalesce(audience,'—'), to_char(created_at,'YYYY-MM')
        ) t;""")
    agg = cur.fetchone()[0] or []
    cur.execute("""
        WITH base AS (
          SELECT city, tag, sentiment, to_char(created_at,'YYYY-MM') ym,
            left(regexp_replace(text,'\\s+',' ','g'),300) txt
          FROM community_comments, unnest(theme_tags) tag
          WHERE source='telegram' AND tag<>'прочее' AND text IS NOT NULL
            AND char_length(text)>25 AND sentiment IS NOT NULL
        ), ranked AS (
          SELECT *, row_number() OVER (PARTITION BY city,tag ORDER BY sentiment ASC) rneg,
                    row_number() OVER (PARTITION BY city,tag ORDER BY sentiment DESC) rpos
          FROM base)
        SELECT city, tag, (rneg<=4) isneg, round(sentiment::numeric,2) s, ym, txt
        FROM ranked WHERE rneg<=4 OR rpos<=4;""")
    ex = collections.defaultdict(lambda: {"neg": [], "pos": []})
    for city, tag, isneg, s, ym, txt in cur.fetchall():
        ex[city + "|" + tag]["neg" if isneg else "pos"].append(
            {"s": float(s) if s is not None else None, "ym": ym, "t": txt})
    cur.close(); conn.close()
    return {"agg": agg, "ex": dict(ex)}


def residents_cached():
    with _lock:
        now = time.time()
        if _cache["res"] is None or now - _cache["t"] > TTL:
            _cache["res"] = fetch_residents(); _cache["t"] = now
        return _cache["res"], int(now - _cache["t"])


def load(name):
    with open(os.path.join(BASE, name), encoding="utf-8") as f:
        return f.read()


def read_version():
    """Commit прода из BASE/VERSION (пишет deploy_live.sh: `git rev-parse REF` = полный SHA).
    None, если файла нет / не читается — health не должен падать (P0#2 «Git=источник истины»)."""
    try:
        with open(os.path.join(BASE, "VERSION"), encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


# ======================= КП-UI: копипаст-панель (аддитивно) =======================
def q_all(sql, params=None):
    conn = psycopg2.connect(db_url(), connect_timeout=15)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SET search_path TO praktika, public;")
            cur.execute(sql, params or ())
            rows = cur.fetchall()
        conn.commit()
        return [dict(r) for r in rows]
    finally:
        conn.close()


SQL_PROGRESS = """
SELECT fo, region, city, panel_status, discovery_status, discovered_at,
       cand_pending, cand_approved
FROM cp_discovery_progress
ORDER BY fo NULLS LAST, region, city
"""

SQL_CANDIDATES = """
SELECT pu.public_id, pu.platform, pu.ext_id, pu.name, pu.url, pu.members,
       pu.kind, pu.hits, pu.discovered_for, pu.discovered_at,
       pc.region, pc.cluster_id, cl.fo
FROM publics pu
LEFT JOIN panel_cities pc ON pc.city = pu.discovered_for
LEFT JOIN panel_clusters cl ON cl.cluster_id = pc.cluster_id
WHERE pu.sel_status = 'pending'
ORDER BY pu.discovered_for, pu.members DESC NULLS LAST, pu.name
"""

SQL_DECIDE = """
UPDATE publics SET sel_status = %(decision)s
 WHERE public_id = ANY(%(ids)s) AND sel_status = 'pending'
RETURNING public_id, name, platform, discovered_for
"""


def cp_progress():
    rows = q_all(SQL_PROGRESS)
    return {"rows": rows, "summary": _prog_summary(rows)}


def _prog_summary(rows):
    return {
        "cities_total": len(rows),
        "cities_done": sum(1 for r in rows if r["discovery_status"] == "done"),
        "cities_active": sum(1 for r in rows if r["panel_status"] == "active"),
        "cand_pending": sum(int(r["cand_pending"] or 0) for r in rows),
        "cand_approved": sum(int(r["cand_approved"] or 0) for r in rows),
    }


def cp_candidates():
    rows = q_all(SQL_CANDIDATES)
    groups = {}
    for r in rows:
        g = groups.setdefault(r["discovered_for"] or "—", {
            "city": r["discovered_for"], "region": r.get("region"),
            "fo": r.get("fo"), "items": []})
        g["items"].append(r)
    ordered = sorted(groups.values(), key=lambda g: (g["fo"] or "я", g["region"] or "", g["city"] or ""))
    return {"groups": ordered, "total": len(rows)}


SQL_AUDIT = """
INSERT INTO cp_audit (actor, action, target_type, target_id, old_value, new_value, note)
VALUES (%(actor)s, %(action)s, 'public', %(target_id)s, 'pending', %(new)s, %(note)s)
"""


def cp_decide(ids, decision, remote):
    """UPDATE publics.sel_status + строка cp_audit В ОДНОЙ ТРАНЗАКЦИИ.
    Контракт Фундамента (migrations/2026-07-13c_cp_audit.sql): каждый guarded-write пишет аудит
    в той же транзакции; append-only (без файла). action = sel_approve|sel_reject."""
    action = "sel_approve" if decision == "approved" else "sel_reject"
    conn = psycopg2.connect(db_url(), connect_timeout=15)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("SET search_path TO praktika, public;")
            cur.execute(SQL_DECIDE, {"ids": ids, "decision": decision})
            updated = cur.fetchall()
            for u in updated:
                cur.execute(SQL_AUDIT, {"actor": ACTOR, "action": action,
                            "target_id": u["public_id"], "new": decision, "note": remote})
        conn.commit()
        return {"updated": [u["public_id"] for u in updated], "count": len(updated)}
    except Exception:
        conn.rollback(); raise
    finally:
        conn.close()


# --- демо (CP_DEMO=1): синтетика без БД, для локального визуального теста ---
_DEMO = {
    "publics": [
        dict(public_id=1, platform="vk", name="Подслушано Судак", url="https://vk.com/podslushano_sudak",
             members=18400, kind="группа", hits=["Подслушано Судак"], discovered_for="Судак",
             region="Республика Крым", fo="ЮФО", sel_status="pending"),
        dict(public_id=2, platform="vk", name="Судак онлайн | Крым", url="https://vk.com/sudak_online",
             members=9300, kind="группа", hits=["Судак онлайн"], discovered_for="Судак",
             region="Республика Крым", fo="ЮФО", sel_status="pending"),
        dict(public_id=3, platform="tg", name="Судак чат", url="https://t.me/sudak_chat",
             members=4200, kind="чат/супергруппа", hits=["Судак чат"], discovered_for="Судак",
             region="Республика Крым", fo="ЮФО", sel_status="pending"),
        dict(public_id=4, platform="vk", name="Типичный Алейск", url="https://vk.com/aleysk",
             members=6100, kind="группа", hits=["Типичный Алейск"], discovered_for="Алейск",
             region="Алтайский край", fo="СФО", sel_status="pending"),
        dict(public_id=5, platform="vk", name="Алейск рыбалка (тёзка?)", url="https://vk.com/aleysk_fish",
             members=800, kind="группа", hits=["Алейск"], discovered_for="Алейск",
             region="Алтайский край", fo="СФО", sel_status="pending"),
    ],
    "progress": [
        dict(fo="ЮФО", region="Республика Крым", city="Судак", panel_status="active",
             discovery_status="done", discovered_at="2026-07-14T09:00:00Z", cand_pending=3, cand_approved=0),
        dict(fo="ЮФО", region="Республика Крым", city="Саки", panel_status="active",
             discovery_status="pending", discovered_at=None, cand_pending=0, cand_approved=0),
        dict(fo="СФО", region="Алтайский край", city="Алейск", panel_status="active",
             discovery_status="done", discovered_at="2026-07-14T09:05:00Z", cand_pending=2, cand_approved=0),
        dict(fo="СФО", region="Алтайский край", city="Белокуриха", panel_status="active",
             discovery_status="running", discovered_at=None, cand_pending=0, cand_approved=0),
        dict(fo="ЦФО", region="Рязанская область", city="Михайлов", panel_status="active",
             discovery_status="error", discovered_at=None, cand_pending=0, cand_approved=0),
    ],
}


def demo_candidates():
    pend = [p for p in _DEMO["publics"] if p["sel_status"] == "pending"]
    groups = {}
    for r in pend:
        g = groups.setdefault(r["discovered_for"], {"city": r["discovered_for"],
            "region": r["region"], "fo": r["fo"], "items": []})
        g["items"].append(r)
    return {"groups": list(groups.values()), "total": len(pend)}


def demo_progress():
    return {"rows": _DEMO["progress"], "summary": _prog_summary(_DEMO["progress"])}


def demo_decide(ids, decision, remote):
    upd = []
    for p in _DEMO["publics"]:
        if p["public_id"] in ids and p["sel_status"] == "pending":
            p["sel_status"] = decision; upd.append(p)
            for pr in _DEMO["progress"]:
                if pr["city"] == p["discovered_for"]:
                    pr["cand_pending"] = max(0, int(pr["cand_pending"]) - 1)
                    if decision == "approved":
                        pr["cand_approved"] = int(pr["cand_approved"]) + 1
    return {"updated": [u["public_id"] for u in upd], "count": len(upd)}  # demo: аудит в БД не пишем


# ======================= HTTP =======================
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _norm(self):
        """Путь без query/хвостового слэша и без необязательного префикса /live (Caddy его срезает)."""
        p = self.path.split("?", 1)[0].rstrip("/")
        if p.startswith("/live"):
            p = p[len("/live"):]
        return p

    def _send(self, code, body, ctype):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str), "application/json; charset=utf-8")

    def _can_write(self):
        """§5б: токен задан → нужен X-CP-Token (публичный режим); иначе → только localhost (туннель)."""
        token = None if DEMO else env_get("CP_WRITE_TOKEN")
        if token:
            return self.headers.get("X-CP-Token") == token
        return self.client_address[0] in LOCAL_HOSTS

    def do_GET(self):
        path = self._norm()
        try:
            if path in ("", "/index.html"):
                return self._send(200, load("cube_live.html"), "text/html; charset=utf-8")
            if path == "/api/cube.json":
                res, _ = residents_cached()
                payload = {"data": json.loads(load("cube_data.json")),
                           "reviews": json.loads(load("cube_reviews.json")), "res": res}
                return self._send(200, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8")
            if path == "/api/health":
                res, age = residents_cached()
                return self._json(200, {"ok": True, "version": read_version(),
                                        "agg_rows": len(res["agg"]), "cache_age_s": age})
            # --- КП-UI ---
            if path == "/cp":
                return self._send(200, load("cp_admin.html"), "text/html; charset=utf-8")
            if path == "/api/cp/whoami":
                return self._json(200, {"can_write": self._can_write(), "remote": self.client_address[0],
                                        "demo": DEMO, "actor": ACTOR,
                                        "auth": "token" if (not DEMO and env_get("CP_WRITE_TOKEN")) else "tunnel"})
            if path == "/api/cp/candidates":
                return self._json(200, demo_candidates() if DEMO else cp_candidates())
            if path == "/api/cp/progress":
                return self._json(200, demo_progress() if DEMO else cp_progress())
            return self._send(404, "not found", "text/plain; charset=utf-8")
        except Exception as e:  # noqa: BLE001
            return self._send(500, "error: " + str(e), "text/plain; charset=utf-8")

    def do_POST(self):
        path = self._norm()
        if path != "/api/cp/decide":
            return self._send(404, "not found", "text/plain; charset=utf-8")
        if not self._can_write():
            return self._json(403, {"error": "write не авторизован (нужен X-CP-Token или доступ с localhost за туннелем)"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(n) or b"{}")
            decision = payload.get("decision")
            if decision not in ("approved", "rejected"):
                return self._json(400, {"error": "decision must be approved|rejected"})
            ids = payload.get("public_ids") or ([payload["public_id"]] if payload.get("public_id") else [])
            ids = [int(i) for i in ids]
            if not ids:
                return self._json(400, {"error": "public_id|public_ids обязателен"})
            remote = self.client_address[0]
            res = demo_decide(ids, decision, remote) if DEMO else cp_decide(ids, decision, remote)
            return self._json(200, res)
        except Exception as e:  # noqa: BLE001
            return self._json(500, {"error": f"{type(e).__name__}: {str(e)[:300]}"})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"live+cp на 127.0.0.1:{PORT}  BASE={BASE}  {'DEMO(без БД)' if DEMO else 'БД='+ENV}  аудит->таблица praktika.cp_audit")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
