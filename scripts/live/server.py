#!/usr/bin/env python3
# Лёгкий live-OLAP без внешних зависимостей (stdlib http.server + psycopg2).
# Отдаёт наш куб (cube_live.html) и агрегаты жительского корпуса вживую из БД praktika
# с осью «время». Слушает 127.0.0.1:8600, за Caddy handle_path /live*.
import json, time, threading, collections, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import psycopg2

BASE = "/opt/cube-app"
ENV  = "/opt/praktika/.env"
PORT = 8600
TTL  = 600
_lock = threading.Lock()
_cache = {"t": 0.0, "res": None}

def db_url():
    for line in open(ENV, encoding="utf-8"):
        line = line.strip()
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("DATABASE_URL не найден")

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

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def _send(self, code, body, ctype):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)
    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        try:
            if path in ("", "/index.html"):
                self._send(200, load("cube_live.html"), "text/html; charset=utf-8")
            elif path == "/api/cube.json":
                res, _ = residents_cached()
                payload = {"data": json.loads(load("cube_data.json")),
                           "reviews": json.loads(load("cube_reviews.json")),
                           "res": res}
                self._send(200, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8")
            elif path == "/api/health":
                res, age = residents_cached()
                self._send(200, json.dumps({"ok": True, "agg_rows": len(res["agg"]), "cache_age_s": age}), "application/json")
            else:
                self._send(404, "not found", "text/plain; charset=utf-8")
        except Exception as e:
            self._send(500, "error: " + str(e), "text/plain; charset=utf-8")
    def log_message(self, *a):
        pass

if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
