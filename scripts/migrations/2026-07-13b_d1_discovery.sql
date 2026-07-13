-- Практика 2026 — миграция D1-discovery: tracking городов + выбор пабликов + прогресс. 2026-07-13.
-- Аддитивно (ADD COLUMN IF NOT EXISTS). Владелец DDL — КП-Фундамент. Контракт: postановка §10.
-- Запуск: python scripts/run_sql.py scripts/migrations/2026-07-13b_d1_discovery.sql

BEGIN;
SET search_path TO praktika, public;

-- panel_cities: статус проработки discovery + дизамбигуация (что проработано / что нет)
ALTER TABLE panel_cities
  ADD COLUMN IF NOT EXISTS discovery_status text NOT NULL DEFAULT 'pending'
    CHECK (discovery_status IN ('pending','running','done','error')),
  ADD COLUMN IF NOT EXISTS discovered_at timestamptz,
  ADD COLUMN IF NOT EXISTS discovery_note text,
  ADD COLUMN IF NOT EXISTS geo_tokens text[],   -- город + область (гео-верификация)
  ADD COLUMN IF NOT EXISTS exclude    text[],   -- тёзки/омонимы (match:word)
  ADD COLUMN IF NOT EXISTS signatures text[];   -- промысел/бренд/резонанс (сид-якоря)

CREATE INDEX IF NOT EXISTS ix_panel_cities_disco ON panel_cities (discovery_status);

-- publics: выбор в UI (курирование) + провенанс discovery
ALTER TABLE publics
  ADD COLUMN IF NOT EXISTS sel_status text NOT NULL DEFAULT 'pending'
    CHECK (sel_status IN ('pending','approved','rejected')),
  ADD COLUMN IF NOT EXISTS discovered_for text,
  ADD COLUMN IF NOT EXISTS discovered_at  timestamptz,
  ADD COLUMN IF NOT EXISTS members integer,
  ADD COLUMN IF NOT EXISTS kind    text,
  ADD COLUMN IF NOT EXISTS hits    text[];

CREATE INDEX IF NOT EXISTS ix_publics_sel ON publics (sel_status);

-- Прогресс discovery для UI: город → статус + счётчики кандидатов
CREATE OR REPLACE VIEW cp_discovery_progress AS
SELECT
  cl.fo, cl.region, pc.city, pc.status AS panel_status, pc.discovery_status, pc.discovered_at,
  count(pu.*) FILTER (WHERE pu.sel_status = 'pending')  AS cand_pending,
  count(pu.*) FILTER (WHERE pu.sel_status = 'approved') AS cand_approved
FROM panel_cities pc
JOIN panel_clusters cl USING (cluster_id)
LEFT JOIN publics pu ON pu.discovered_for = pc.city
GROUP BY cl.fo, cl.region, pc.city, pc.status, pc.discovery_status, pc.discovered_at;

COMMIT;

-- === Проверка ===
-- SELECT discovery_status, count(*) FROM panel_cities GROUP BY 1;
-- SELECT * FROM cp_discovery_progress WHERE panel_status='active' ORDER BY fo, region, city;
