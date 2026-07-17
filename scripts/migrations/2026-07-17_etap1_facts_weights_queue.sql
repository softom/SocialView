-- Миграция 2026-07-17 · Этап 1 (кухня): факты + веса(провенанс) + очередь
-- АДДИТИВНАЯ: новые таблицы + 1 nullable-колонка. Существующие данные не трогаем.
-- Откат = DROP новых объектов. Идемпотентна (IF NOT EXISTS / ON CONFLICT).
SET search_path TO praktika;

-- ============ DDL (атомарно) ============
BEGIN;

ALTER TABLE communities ADD COLUMN IF NOT EXISTS kind text;   -- broadcast/discussion/flat_chat

CREATE TABLE IF NOT EXISTS authors (               -- ФАКТ: автор (per source)
  author_hash text NOT NULL, source text NOT NULL,
  first_seen timestamptz, last_seen timestamptz,
  total_posts int, active_days int,
  PRIMARY KEY (author_hash, source));

CREATE TABLE IF NOT EXISTS author_city (           -- ФАКТ: где реально виден (seen_in)
  author_hash text NOT NULL, source text NOT NULL, city text NOT NULL,
  posts int, active_days int, first_seen timestamptz, last_seen timestamptz,
  PRIMARY KEY (author_hash, source, city));

CREATE TABLE IF NOT EXISTS community_edges (        -- ФАКТ: упоминание канал→канал
  src_community_id bigint NOT NULL, dst_ref text NOT NULL, dst_type text,
  source text, mentions int, first_seen timestamptz, last_seen timestamptz,
  PRIMARY KEY (src_community_id, dst_ref));

CREATE TABLE IF NOT EXISTS author_geo (            -- ВЫВОД: вес автора к городу (провенанс)
  author_hash text NOT NULL, source text NOT NULL, city text NOT NULL,
  weight_rough numeric, weight_fine numeric, confidence numeric,
  method text, version int, updated_at timestamptz DEFAULT now(),
  PRIMARY KEY (author_hash, source, city));

CREATE TABLE IF NOT EXISTS community_geo (         -- ВЫВОД: вес канала к городу (провенанс)
  community_id bigint NOT NULL, city text NOT NULL,
  weight_rough numeric, weight_fine numeric, confidence numeric,
  method text, version int, updated_at timestamptz DEFAULT now(),
  PRIMARY KEY (community_id, city));

CREATE TABLE IF NOT EXISTS collection_jobs (       -- ОЧЕРЕДЬ (демоны читают/пишут)
  id bigserial PRIMARY KEY,
  community_id bigint, target_ref text, source text, city_hint text,
  status text,                                     -- новый/в_сборе/выработан/догон
  weight_rough numeric, weight_fine numeric, confidence numeric, method text,
  origin text,                                     -- имя/ссылка
  cursor text, last_backfill timestamptz, last_refresh timestamptz,
  leased_by text, leased_at timestamptz,
  created_at timestamptz DEFAULT now(), updated_at timestamptz DEFAULT now(),
  UNIQUE (community_id, source));

COMMIT;

-- ============ BACKFILL из уже собранного ============

-- kind: тип канала по данным (авторы + доля reply)
UPDATE communities co SET kind = t.kind FROM (
  SELECT community_id,
    CASE WHEN count(distinct author_hash) <= 3 THEN 'broadcast'
         WHEN 100.0*count(*) FILTER (WHERE reply_to_msg IS NOT NULL AND reply_to_msg<>'')/count(*) >= 40
           THEN 'discussion' ELSE 'flat_chat' END AS kind
  FROM community_comments GROUP BY community_id) t
WHERE co.id = t.community_id;

-- authors (факт)
INSERT INTO authors (author_hash, source, first_seen, last_seen, total_posts, active_days)
SELECT author_hash, source, min(created_at), max(created_at), count(*), count(distinct created_at::date)
FROM community_comments WHERE author_hash IS NOT NULL GROUP BY author_hash, source
ON CONFLICT (author_hash, source) DO UPDATE SET
  first_seen=excluded.first_seen, last_seen=excluded.last_seen,
  total_posts=excluded.total_posts, active_days=excluded.active_days;

-- author_city (факт: seen_in по городам)
INSERT INTO author_city (author_hash, source, city, posts, active_days, first_seen, last_seen)
SELECT author_hash, source, city, count(*), count(distinct created_at::date), min(created_at), max(created_at)
FROM community_comments WHERE author_hash IS NOT NULL GROUP BY author_hash, source, city
ON CONFLICT (author_hash, source, city) DO UPDATE SET
  posts=excluded.posts, active_days=excluded.active_days,
  first_seen=excluded.first_seen, last_seen=excluded.last_seen;

-- author_geo (грубый вес = гео-вектор, уверенность = масса по дням)
INSERT INTO author_geo (author_hash, source, city, weight_rough, confidence, method, version)
SELECT ac.author_hash, ac.source, ac.city,
       round(ac.posts::numeric / NULLIF(a.total_posts,0), 4),
       round(least(1.0, ac.active_days::numeric/30.0), 3),
       'rough_sql_v1', 1
FROM author_city ac JOIN authors a USING (author_hash, source)
ON CONFLICT (author_hash, source, city) DO UPDATE SET
  weight_rough=excluded.weight_rough, confidence=excluded.confidence,
  method=excluded.method, version=excluded.version, updated_at=now();

-- community_geo (грубый вес = доля резидентов >=0.9; broadcast→0; уверенность = число авторов)
INSERT INTO community_geo (community_id, city, weight_rough, confidence, method, version)
SELECT cc.community_id, cc.city,
  CASE WHEN count(distinct cc.author_hash) <= 3 THEN 0
       ELSE round(count(distinct cc.author_hash) FILTER (WHERE ag.weight_rough >= 0.9)::numeric
                  / NULLIF(count(distinct cc.author_hash),0), 4) END,
  round(least(1.0, count(distinct cc.author_hash)::numeric/10.0), 3),
  'rough_sql_v1', 1
FROM community_comments cc
LEFT JOIN author_geo ag ON ag.author_hash=cc.author_hash AND ag.source=cc.source AND ag.city=cc.city
GROUP BY cc.community_id, cc.city
ON CONFLICT (community_id, city) DO UPDATE SET
  weight_rough=excluded.weight_rough, confidence=excluded.confidence,
  method=excluded.method, version=excluded.version, updated_at=now();

-- collection_jobs: сид из уже собранного = один job на канал, статус 'выработан'
INSERT INTO collection_jobs (community_id, target_ref, source, city_hint, status,
                             weight_rough, confidence, method, origin, last_backfill)
SELECT d.community_id, co.url, d.source, d.city_hint, 'выработан',
       cg.weight_rough, cg.confidence, 'rough_sql_v1', 'имя', now()
FROM (
  SELECT community_id, source, (array_agg(city ORDER BY n DESC))[1] AS city_hint
  FROM (SELECT community_id, source, city, count(*) n FROM community_comments GROUP BY 1,2,3) x
  GROUP BY community_id, source) d
LEFT JOIN communities co ON co.id = d.community_id
LEFT JOIN community_geo cg ON cg.community_id = d.community_id AND cg.city = d.city_hint
ON CONFLICT (community_id, source) DO NOTHING;

-- community_edges (упоминания канал→канал; v1 — сырой, ref-ы требуют чистки: vk:wall = ссылки на посты)
INSERT INTO community_edges (src_community_id, dst_ref, dst_type, source, mentions, first_seen, last_seen)
SELECT community_id, ref, min(dtype), min(source), count(*), min(created_at), max(created_at)
FROM (
  SELECT community_id, source, created_at, 'vk:'||(regexp_matches(text,'\[(?:club|public)(\d+)\|','g'))[1] ref, 'vk_community' dtype
  FROM community_comments WHERE text ~ '\[(club|public)\d+\|'
  UNION ALL
  SELECT community_id, source, created_at, 'tme:'||lower((regexp_matches(text,'t\.me/([A-Za-z0-9_]{3,})','g'))[1]), 'tme'
  FROM community_comments WHERE text ~ 't\.me/[A-Za-z0-9_]{3,}'
  UNION ALL
  SELECT community_id, source, created_at, 'vk:'||lower((regexp_matches(text,'vk\.com/([A-Za-z0-9_.]{3,})','g'))[1]), 'vk_url'
  FROM community_comments WHERE text ~ 'vk\.com/[A-Za-z0-9_.]{3,}'
) m
GROUP BY community_id, ref
ON CONFLICT (src_community_id, dst_ref) DO UPDATE SET mentions=excluded.mentions, last_seen=excluded.last_seen;
