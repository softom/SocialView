-- refresh_facts.sql — пересчёт фактов и ГРУБЫХ весов после сбора (процедуры 4–6 «кухни»).
-- Re-runnable (идемпотентно, ON CONFLICT). v1 = полный пересчёт (быстро на текущем объёме);
-- scoped/инкрементальный по затронутым каналам — оптимизация на потом.
-- НЕ трогает weight_fine (его пишет анализ/LLM). Эффективный вес = fine ?? rough.
-- Запуск: python run_sql.py collector/refresh_facts.sql   (или psql -f)
SET search_path TO praktika;

-- (4-факт) тип канала: авторы + доля reply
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

-- author_city (факт: seen_in)
INSERT INTO author_city (author_hash, source, city, posts, active_days, first_seen, last_seen)
SELECT author_hash, source, city, count(*), count(distinct created_at::date), min(created_at), max(created_at)
FROM community_comments WHERE author_hash IS NOT NULL GROUP BY author_hash, source, city
ON CONFLICT (author_hash, source, city) DO UPDATE SET
  posts=excluded.posts, active_days=excluded.active_days,
  first_seen=excluded.first_seen, last_seen=excluded.last_seen;

-- (4-вес) author_geo: грубый вес = гео-вектор; уверенность = масса по дням
INSERT INTO author_geo (author_hash, source, city, weight_rough, confidence, method, version)
SELECT ac.author_hash, ac.source, ac.city,
       round(ac.posts::numeric / NULLIF(a.total_posts,0), 4),
       round(least(1.0, ac.active_days::numeric/30.0), 3),
       'rough_sql_v1', 1
FROM author_city ac JOIN authors a USING (author_hash, source)
ON CONFLICT (author_hash, source, city) DO UPDATE SET
  weight_rough=excluded.weight_rough, confidence=excluded.confidence,
  method=excluded.method, version=excluded.version, updated_at=now();

-- (5-вес) community_geo: грубый вес = доля резидентов >=0.9; broadcast→0; уверенность = число авторов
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

-- (6) community_edges: упоминания канал→канал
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

-- чистка рёбер от не-каналов (ссылки на посты/медиа/профили)
DELETE FROM community_edges
WHERE dst_ref ~ '^vk:(wall|photo|video|feed|im|topic|album|market|app|search|write|away|id[0-9]|public$|club$|,|\.)'
   OR length(dst_ref) < 6
   OR dst_ref ~ '^tme:(joinchat|s|c|\+)$';
