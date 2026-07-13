-- Практика 2026 — HP0-зонд: есть ли копипаста Суздаль (Владимирская) ∩ рязанские города? 2026-07-13.
-- READ-ONLY. Первый ответ «часть копипаст-сети межобластная» без нового сбора.
-- Нормализация — приближённая к copypasta_lib.normalize (lower + схлоп пробелов + срез ссылок); зонд, не канон.
SET search_path TO praktika, public;

WITH norm AS (
  SELECT city,
         md5(btrim(regexp_replace(regexp_replace(lower(text), 'https?://\S+', '', 'g'),
                                  '\s+', ' ', 'g'))) AS h
  FROM community_comments
  WHERE length(btrim(text)) >= 40         -- отсечь короткие шаблоны/«ок»/стикеры
),
agg AS (
  SELECT h,
         count(*) FILTER (WHERE city = 'Суздаль') AS in_suzdal,
         count(*) FILTER (WHERE city IN ('Рыбное','Михайлов','Скопин','Пронск')) AS in_ryazan,
         array_agg(DISTINCT city) AS cities
  FROM norm GROUP BY h
)
SELECT
  count(*) FILTER (WHERE in_suzdal > 0 AND in_ryazan > 0) AS cross_oblast_texts,
  count(*) FILTER (WHERE in_suzdal > 0)                   AS any_suzdal,
  count(*) FILTER (WHERE in_ryazan > 0)                   AS any_ryazan
FROM agg;

-- Примеры кросс-областных (топ-10 по охвату):
WITH norm AS (
  SELECT city, text,
         md5(btrim(regexp_replace(regexp_replace(lower(text), 'https?://\S+', '', 'g'),
                                  '\s+', ' ', 'g'))) AS h
  FROM community_comments WHERE length(btrim(text)) >= 40
),
agg AS (
  SELECT h, min(text) AS sample, array_agg(DISTINCT city) AS cities,
         count(*) FILTER (WHERE city = 'Суздаль') AS in_suzdal,
         count(*) FILTER (WHERE city IN ('Рыбное','Михайлов','Скопин','Пронск')) AS in_ryazan
  FROM norm GROUP BY h
)
SELECT cardinality(cities) AS n_cities, cities, left(sample, 160) AS sample
FROM agg WHERE in_suzdal > 0 AND in_ryazan > 0
ORDER BY n_cities DESC LIMIT 10;
