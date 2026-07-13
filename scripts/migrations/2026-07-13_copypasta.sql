-- Практика 2026 — миграция трека «Копипаста» (панель + детект/трейс/гео). 2026-07-13.
-- Аддитивна: только новые таблицы (CREATE TABLE IF NOT EXISTS). Core-таблицы (community_comments и др.) НЕ трогаются.
-- Контракт форматов: scripts/copypasta_contract.md (v1). Постановка: «Копипаста — природа и масштаб».
--
-- ⚠️ Применяет ТОЛЬКО сессия КП-Фундамент (владелец DDL КП-таблиц), под явным апрувом Артёма. Демоны схему читают, не альтерят.
-- Запуск локально (через SSH-туннель):
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f scripts/migrations/2026-07-13_copypasta.sql
-- Или на сервере:
--   docker exec -e PGPASSWORD=$PW -i supa_db psql -U praktika -h 127.0.0.1 -d praktika -v ON_ERROR_STOP=1 \
--     < scripts/migrations/2026-07-13_copypasta.sql
--
-- pgvector НЕ требуется в v1 (near-dup = norm_md5 + pg_trgm). Семантический near-dup (эмбеддинг-колонка) — отдельная миграция фазы 2, под апрув.

BEGIN;
SET search_path TO praktika, public;

CREATE EXTENSION IF NOT EXISTS pg_trgm;  -- триграммный near-dup без эмбеддингов (v1)

-- === Конфиг: кластеры сбора (≥3 города/регион) ===
CREATE TABLE IF NOT EXISTS panel_clusters (
  cluster_id  serial PRIMARY KEY,
  region      text NOT NULL,
  fo          text,                          -- федеральный округ
  enabled     boolean NOT NULL DEFAULT false, -- включает КП-UI (HP4); демоны берут только enabled
  source      text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','lead')),
  note        text,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (region)
);

-- === Конфиг: города панели + очередь лидов ===
CREATE TABLE IF NOT EXISTS panel_cities (
  city_id        serial PRIMARY KEY,
  city           text NOT NULL,
  region         text NOT NULL,
  cluster_id     integer REFERENCES panel_clusters(cluster_id),
  population     integer,
  unit_level     text,                        -- город | округ | район (ловушка тер-единицы)
  status         text NOT NULL DEFAULT 'candidate'
                   CHECK (status IN ('candidate','pending','active','paused')),
  source         text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','lead')),
  lead_from_text_id integer,                  -- какой copypasta-текст навёл лид (FK ниже, после texts)
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (city, region)
);
CREATE INDEX IF NOT EXISTS ix_panel_cities_status ON panel_cities (status);

-- === Паблики с гео-меткой ===
CREATE TABLE IF NOT EXISTS publics (
  public_id        serial PRIMARY KEY,
  platform         text NOT NULL CHECK (platform IN ('vk','tg','ok')),
  ext_id           text NOT NULL,             -- id группы / username канала
  name             text,
  url              text,
  geo_class        text CHECK (geo_class IN
                     ('city','district','region','federal','franchise','thematic','unknown')),
  geo_city         text,
  geo_region       text,
  geo_signature    jsonb,                     -- частоты топонимов в постах (Д3)
  franchise_family text,                      -- напр. «топор» — маркер сетевой франшизы
  status           text NOT NULL DEFAULT 'needs_geo'
                     CHECK (status IN ('needs_geo','geo_done')),
  first_seen       timestamptz,
  last_seen        timestamptz,
  UNIQUE (platform, ext_id)
);
CREATE INDEX IF NOT EXISTS ix_publics_status ON publics (status);

-- === Канон текстов копипасты ===
CREATE TABLE IF NOT EXISTS copypasta_texts (
  text_id      serial PRIMARY KEY,
  norm_md5     char(32) NOT NULL UNIQUE,      -- md5(normalize(text)) — дедуп ГЛОБАЛЬНЫЙ
  text_sample  text,
  first_seen   timestamptz,
  city_count   integer NOT NULL DEFAULT 0,    -- distinct городов
  public_count integer NOT NULL DEFAULT 0,
  scale        text CHECK (scale IN ('city','district','region','interregion','federal')), -- нижняя граница
  kind         text CHECK (kind IN ('official','farm','political','organic','unknown')),
  sync_flag    boolean,                       -- ≤2 дня по нескольким пабликам
  to_trace     boolean NOT NULL DEFAULT false,-- кандидат на трейс (КП-Д2)
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_texts_to_trace ON copypasta_texts (to_trace) WHERE to_trace;
CREATE INDEX IF NOT EXISTS ix_texts_sample_trgm ON copypasta_texts USING gin (text_sample gin_trgm_ops);

-- FK лида из городов на текст (после создания copypasta_texts)
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_panel_cities_lead_text') THEN
    ALTER TABLE panel_cities
      ADD CONSTRAINT fk_panel_cities_lead_text
      FOREIGN KEY (lead_from_text_id) REFERENCES copypasta_texts(text_id);
  END IF;
END $$;

-- === Встречаемость: текст × паблик × дата ===
CREATE TABLE IF NOT EXISTS sightings (
  sighting_id  bigserial PRIMARY KEY,
  text_id      integer NOT NULL REFERENCES copypasta_texts(text_id),
  public_id    integer NOT NULL REFERENCES publics(public_id),
  posted_at    timestamptz,
  city         text,                          -- резолв на город (если известен)
  source_scope text NOT NULL CHECK (source_scope IN ('panel','external')), -- panel=Д1, external=Д2
  author_hash  text,
  UNIQUE (text_id, public_id, posted_at)
);
CREATE INDEX IF NOT EXISTS ix_sightings_text ON sightings (text_id);
CREATE INDEX IF NOT EXISTS ix_sightings_public ON sightings (public_id);

COMMIT;

-- === Проверка после применения ===
-- \dt praktika.panel_clusters praktika.panel_cities praktika.publics praktika.copypasta_texts praktika.sightings
-- SELECT count(*) FROM panel_clusters; SELECT count(*) FROM panel_cities;
