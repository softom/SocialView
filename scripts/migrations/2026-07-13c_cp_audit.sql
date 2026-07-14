-- Практика 2026 — миграция аудит-лога UI (КП-Фундамент, 2026-07-13).
-- Заявка от КП-UI: нужен аудит write-действий (апрув пабликов, вкл/выкл кластера, актив города).
-- Решение Фундамента: ТАБЛИЦА (не файл) — атомарно с guarded-write, запрашиваемо, в бэкапе БД.
-- Аддитивно. Запуск: python scripts/run_sql.py scripts/migrations/2026-07-13c_cp_audit.sql

BEGIN;
SET search_path TO praktika, public;

CREATE TABLE IF NOT EXISTS cp_audit (
  audit_id    bigserial PRIMARY KEY,
  ts          timestamptz NOT NULL DEFAULT now(),
  actor       text NOT NULL,            -- личность за auth (логин/метка токена); 'system' для авто
  action      text NOT NULL,            -- sel_approve|sel_reject|cluster_enable|cluster_disable|city_activate|city_pause|…
  target_type text NOT NULL CHECK (target_type IN ('public','cluster','city')),
  target_id   integer,                  -- public_id | cluster_id | city_id
  old_value   text,
  new_value   text,
  note        text
);
CREATE INDEX IF NOT EXISTS ix_cp_audit_ts     ON cp_audit (ts);
CREATE INDEX IF NOT EXISTS ix_cp_audit_target ON cp_audit (target_type, target_id);

COMMIT;

-- Контракт для КП-UI: КАЖДЫЙ guarded-write пишет строку аудита В ТОЙ ЖЕ ТРАНЗАКЦИИ. Пример:
--   BEGIN;
--     UPDATE praktika.publics SET sel_status='approved' WHERE public_id=%s;
--     INSERT INTO praktika.cp_audit(actor,action,target_type,target_id,old_value,new_value)
--       VALUES (%s,'sel_approve','public',%s,'pending','approved');
--   COMMIT;
-- Append-only по соглашению: UPDATE/DELETE по cp_audit не делаем.
-- === Проверка ===
-- SELECT count(*) FROM cp_audit;
