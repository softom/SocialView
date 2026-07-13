-- Практика 2026 — засев панели v2: выход за ЦФО (Крым, Кубань, Алтай). 2026-07-13.
-- Запрос Артёма: добавить в первую выборку крымский, кубанский (станицы) и алтайский кластеры —
-- разнести панель по ФО (ЦФО → +ЮФО +СФО) для различения interregion vs federal.
-- Применять ПОСЛЕ 2026-07-13_copypasta.sql (и seed_panel_v1.sql). Идемпотентно (ON CONFLICT DO NOTHING).
-- status='active' = утверждён Артёмом и в наборе сбора Д1 (не обязательно «уже собран»).
-- population станиц — вручную (нет в справочнике городов); города Крыма/Алтая добэкфилит backfill_panel_pop.py из CSV.
--
-- ⚠️ ТЁЗКИ/ОМОНИМЫ (для Д1 discovery — geo_tokens + negative_ctx, match:word):
--   Судак   — омоним «судак=рыба» (уровень «Рыбное=рыба»): geo судак+крым/феодос + курорт/Генуэзская крепость/Новый Свет; стоп рыболовное/кулинарное.
--   Саки    — омоним «сак/саки»: geo саки+крым + грязелечение/курорт.
--   Славгород — тёзка Славгород (Беларусь, Могилёв): geo славгород+алтай/барнаул.
--   Кущёвская — сигнатура «Цапки»/резонанс-2010 = ВНЕШНИЙ якорь (шум для среды): пометить как signature при enrich.
--   Белогорск (Крым) — НЕ включён: тёзка Белогорск (Амурская обл., ДФО).

BEGIN;
SET search_path TO praktika, public;

INSERT INTO panel_clusters (region, fo, enabled, source, note) VALUES
  ('Республика Крым',    'ЮФО', true, 'manual', 'Курортно-исторический кластер; выход в ЮФО. Тёзки: Судак=рыба, Саки=сак.'),
  ('Краснодарский край', 'ЮФО', true, 'manual', 'Кубанские СТАНИЦЫ (казачья идентичность); unit_level=станица, нет в справочнике городов.'),
  ('Алтайский край',     'СФО', true, 'manual', 'Выход в СФО (из ЦФО). Тёзка: Славгород (Беларусь).')
ON CONFLICT (region) DO NOTHING;

-- Крым (население добэкфилит CSV)
INSERT INTO panel_cities (city, region, cluster_id, unit_level, status, source)
SELECT v.city, v.region, c.cluster_id, 'город', 'active', 'manual'
FROM (VALUES
  ('Судак',      'Республика Крым'),
  ('Саки',       'Республика Крым'),
  ('Бахчисарай', 'Республика Крым'),
  ('Алушта',     'Республика Крым')
) AS v(city, region)
JOIN panel_clusters c ON c.region = v.region
ON CONFLICT (city, region) DO NOTHING;

-- Кубань: станицы (население вручную, unit_level=станица)
INSERT INTO panel_cities (city, region, cluster_id, population, unit_level, status, source)
SELECT v.city, v.region, c.cluster_id, v.pop, 'станица', 'active', 'manual'
FROM (VALUES
  ('Каневская',    'Краснодарский край', 44400),
  ('Кущёвская',    'Краснодарский край', 28300),
  ('Староминская', 'Краснодарский край', 17800)
) AS v(city, region, pop)
JOIN panel_clusters c ON c.region = v.region
ON CONFLICT (city, region) DO NOTHING;

-- Алтай (население добэкфилит CSV)
INSERT INTO panel_cities (city, region, cluster_id, unit_level, status, source)
SELECT v.city, v.region, c.cluster_id, 'город', 'active', 'manual'
FROM (VALUES
  ('Алейск',     'Алтайский край'),
  ('Белокуриха', 'Алтайский край'),
  ('Славгород',  'Алтайский край')
) AS v(city, region)
JOIN panel_clusters c ON c.region = v.region
ON CONFLICT (city, region) DO NOTHING;

COMMIT;

-- === Проверка ===
-- SELECT c.region, c.fo, c.enabled, count(pc.*) FROM panel_clusters c
--   LEFT JOIN panel_cities pc USING(cluster_id) GROUP BY 1,2,3 ORDER BY 2,1;
