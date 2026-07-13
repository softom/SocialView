-- Практика 2026 — миграция «два зеркала» (entity-bridge). 2026-07-10.
-- Идемпотентна и аддитивна: только ADD COLUMN IF NOT EXISTS + бэкфилл провенанса. Без drop/rewrite.
-- ADD COLUMN nullable в Postgres = метаданные, мгновенно (без переписывания таблицы).
--
-- ⚠️ Применяет ОДНА сессия — владелец схемы (во избежание гонки правок между сессиями сбор/обработка).
-- Запуск локально (через SSH-туннель):
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f scripts/migrations/2026-07-10_two_mirrors.sql
-- Или на сервере:
--   docker exec -e PGPASSWORD=$PW -i supa_db psql -U praktika -h 127.0.0.1 -d praktika -v ON_ERROR_STOP=1 \
--     < scripts/migrations/2026-07-10_two_mirrors.sql

BEGIN;
SET search_path TO praktika, public;

ALTER TABLE community_comments
  ADD COLUMN IF NOT EXISTS track             text,    -- resident | external. НАМЕРЕНИЕ сбора, не истина.
  ADD COLUMN IF NOT EXISTS seed_entity       text,    -- провенанс: по какому слову/сущности затянута строка
  ADD COLUMN IF NOT EXISTS relevant_resident boolean, -- зеркало ЖИТЕЛЯ (про городскую среду)
  ADD COLUMN IF NOT EXISTS relevant_external boolean; -- зеркало ТУРИСТА (образ / повод ехать)

-- Легаси-провенанс: весь сбор до external-трека targeted зеркало жителя.
UPDATE community_comments SET track = 'resident' WHERE track IS NULL;

-- Прежний relevant = релевантность среды → переносим в resident-линзу (не теряем работу enrich).
UPDATE community_comments
  SET relevant_resident = relevant
  WHERE relevant_resident IS NULL AND relevant IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_comments_track ON community_comments (city, track);

COMMIT;

-- === Проверка после применения ===
-- SELECT track, count(*) FROM community_comments GROUP BY 1;
-- SELECT count(*) FILTER (WHERE relevant_resident IS NOT NULL) AS res_marked,
--        count(*) FILTER (WHERE relevant_external IS NOT NULL) AS ext_marked
--   FROM community_comments;
