-- Практика 2026 — засев стартовой панели трека «Копипаста». 2026-07-13.
-- ПРЕДЛОЖЕНИЕ КП-Фундамента (стартовые кластеры/города) — под явный апрув Артёма (список городов = его решение, постановка §6).
-- Применять ПОСЛЕ scripts/migrations/2026-07-13_copypasta.sql. Идемпотентно (ON CONFLICT DO NOTHING).
-- population = NULL: бэкфилл из Данные/города_РФ.csv отдельным шагом (не блокирует засев).
--
-- Логика панели (постановка §6): кластер = ≥3 города В ОДНОМ регионе (внутрирегиональная триангуляция).
-- Вложенность: несколько кластеров в ЦФО (region vs interregion) + кластеры в других ФО (interregion vs federal).
-- enabled=true — только там, где корпус уже есть (Рязань, Владимир-ядро); остальное candidate/выкл до GO.

BEGIN;
SET search_path TO praktika, public;

-- === Кластеры ===
INSERT INTO panel_clusters (region, fo, enabled, source, note) VALUES
  ('Рязанская область',    'ЦФО', true,  'manual', 'Готовый кластер: корпус уже собран (ядро проекта).'),
  ('Владимирская область', 'ЦФО', true,  'manual', 'Суздаль есть; дорастить до ≥3 (Юрьев-Польский, Гороховец).'),
  ('Тульская область',     'ЦФО', false, 'manual', 'Второй кластер ЦФО — различить region vs interregion. Ждёт сбора.')
ON CONFLICT (region) DO NOTHING;

-- === Города (status: active = уже в корпусе / candidate = ждёт discovery+сбора) ===
-- Рязанский кластер
INSERT INTO panel_cities (city, region, cluster_id, unit_level, status, source)
SELECT v.city, v.region, c.cluster_id, v.unit_level, v.status, 'manual'
FROM (VALUES
  ('Михайлов', 'Рязанская область', 'город', 'active'),
  ('Скопин',   'Рязанская область', 'город', 'active'),
  ('Рыбное',   'Рязанская область', 'округ', 'active'),
  ('Пронск',   'Рязанская область', 'пгт',   'active'),
  ('Касимов',  'Рязанская область', 'город', 'candidate')  -- обсуждался как компаратор типологии; тёзки — kasimov_block_proposal
) AS v(city, region, unit_level, status)
JOIN panel_clusters c ON c.region = v.region
ON CONFLICT (city, region) DO NOTHING;

-- Владимирский кластер
INSERT INTO panel_cities (city, region, cluster_id, unit_level, status, source)
SELECT v.city, v.region, c.cluster_id, v.unit_level, v.status, 'manual'
FROM (VALUES
  ('Суздаль',        'Владимирская область', 'город', 'active'),
  ('Юрьев-Польский', 'Владимирская область', 'город', 'candidate'),
  ('Гороховец',      'Владимирская область', 'город', 'candidate')
) AS v(city, region, unit_level, status)
JOIN panel_clusters c ON c.region = v.region
ON CONFLICT (city, region) DO NOTHING;

-- Тульский кластер (кандидаты, кластер выключен до GO)
INSERT INTO panel_cities (city, region, cluster_id, unit_level, status, source)
SELECT v.city, v.region, c.cluster_id, v.unit_level, 'candidate', 'manual'
FROM (VALUES
  ('Богородицк', 'Тульская область', 'город'),
  ('Ефремов',    'Тульская область', 'город'),
  ('Узловая',    'Тульская область', 'город')
) AS v(city, region, unit_level)
JOIN panel_clusters c ON c.region = v.region
ON CONFLICT (city, region) DO NOTHING;

COMMIT;

-- Кластеры других ФО (СЗФО/ПФО/ЮФО/СФО) добавляются позже — вручную или по лидам (Д3→UI), под апрув.
-- === Проверка ===
-- SELECT c.region, c.enabled, count(pc.*) FILTER (WHERE pc.status='active') AS active,
--        count(pc.*) FILTER (WHERE pc.status='candidate') AS cand
--   FROM panel_clusters c LEFT JOIN panel_cities pc USING (cluster_id) GROUP BY 1,2 ORDER BY 1;
