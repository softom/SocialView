#!/usr/bin/env python3
# Пересобирает /var/www/2vhutemas/cube.html из живой БД praktika (жительский корпус)
# + стабильных снимков мест/отзывов. Запускается таймером praktika-cube.
import os, re, json, collections, psycopg2

BASE   = "/opt/praktika/cube"
TPL    = os.path.join(BASE, "cube_template.html")
PLACES = os.path.join(BASE, "cube_data.json")
REVS   = os.path.join(BASE, "cube_reviews.json")
OUT    = "/var/www/2vhutemas/cube.html"
ENV    = "/opt/praktika/.env"

def db_url():
    for line in open(ENV, encoding="utf-8"):
        line = line.strip()
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("DATABASE_URL не найден в " + ENV)

def fetch_residents(cur):
    # агрегаты: город × тема × аудитория (без 'прочее')
    cur.execute("""
        SET search_path TO praktika, public;
    """)
    cur.execute("""
        SELECT json_agg(row_to_json(t)) FROM (
          SELECT city, tag, coalesce(audience,'—') aud,
            count(*) n, round(sum(sentiment)::numeric,3) ssum,
            count(sentiment) sn, count(*) FILTER (WHERE sentiment<-0.1) neg
          FROM community_comments, unnest(theme_tags) tag
          WHERE source='telegram' AND tag<>'прочее'
          GROUP BY city, tag, coalesce(audience,'—')
        ) t;
    """)
    agg = cur.fetchone()[0] or []
    # примеры: по 4 самых нег./поз. на (город,тема)
    cur.execute("""
        WITH base AS (
          SELECT city, tag, sentiment,
            to_char(created_at,'YYYY-MM') ym,
            left(regexp_replace(text,'\\s+',' ','g'),300) txt
          FROM community_comments, unnest(theme_tags) tag
          WHERE source='telegram' AND tag<>'прочее' AND text IS NOT NULL
            AND char_length(text)>25 AND sentiment IS NOT NULL
        ), ranked AS (
          SELECT *, row_number() OVER (PARTITION BY city,tag ORDER BY sentiment ASC) rneg,
                    row_number() OVER (PARTITION BY city,tag ORDER BY sentiment DESC) rpos
          FROM base
        )
        SELECT city, tag, (rneg<=4) isneg, round(sentiment::numeric,2) s, ym, txt
        FROM ranked WHERE rneg<=4 OR rpos<=4;
    """)
    ex = collections.defaultdict(lambda: {"neg": [], "pos": []})
    for city, tag, isneg, s, ym, txt in cur.fetchall():
        rec = {"s": float(s) if s is not None else None, "ym": ym, "t": txt}
        ex[city + "|" + tag]["neg" if isneg else "pos"].append(rec)
    return {"agg": agg, "ex": dict(ex)}

def js(o):
    return json.dumps(o, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")

def main():
    conn = psycopg2.connect(db_url()); cur = conn.cursor()
    res = fetch_residents(cur)
    cur.close(); conn.close()
    data = json.load(open(PLACES, encoding="utf-8"))
    revs = json.load(open(REVS, encoding="utf-8"))
    inject = ("const DATA=%s;\nconst REVIEWS_EMBED=%s;\nconst RES_EMBED=%s;"
              % (js(data), js(revs), js(res)))
    html = open(TPL, encoding="utf-8").read().replace("/*__INJECT__*/", inject)
    tmp = OUT + ".tmp"
    open(tmp, "w", encoding="utf-8").write(html)
    os.replace(tmp, OUT)  # атомарная подмена
    print("cube.html: %d КБ | agg=%d | ex-ключей=%d"
          % (len(html.encode()) / 1024, len(res["agg"]), len(res["ex"])))

if __name__ == "__main__":
    main()
