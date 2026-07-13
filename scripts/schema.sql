-- Практика 2026 — соцсети (community_*). Подмножество [[Схема БД]] для запуска коллектора.
-- Совместимо с любым PostgreSQL (в т.ч. Supabase). PostGIS здесь не нужен (он для places/reviews).
-- Всё в отдельной схеме praktika — чтобы не пересекаться с таблицами ЗПР в общей Supabase.

CREATE SCHEMA IF NOT EXISTS praktika;
SET search_path TO praktika, public;

CREATE TABLE IF NOT EXISTS communities (
  id       bigserial PRIMARY KEY,
  city     text NOT NULL,                 -- Суздаль | Михайлов | Рыбное
  source   text NOT NULL,                 -- vk | ok | telegram
  name     text,
  url      text,                          -- username или 'tg:<chat_id>'
  members  integer,
  UNIQUE (source, url)
);

CREATE TABLE IF NOT EXISTS community_posts (
  id            bigserial PRIMARY KEY,
  community_id  bigint REFERENCES communities(id),
  posted_at     timestamptz,
  text          text,
  theme_tags    text[],
  sentiment     numeric
);

-- Комментарии/реплики — главный носитель «голоса жителя».
CREATE TABLE IF NOT EXISTS community_comments (
  id            bigserial PRIMARY KEY,
  post_id       bigint REFERENCES community_posts(id),
  community_id  bigint REFERENCES communities(id),
  source_msg_id text,                     -- TG: message_id — надёжный дедуп
  -- === Метаданные реплики (пишутся при ingest) ===
  city          text NOT NULL,            -- ГОРОД
  source        text NOT NULL,            -- ИСТОЧНИК (telegram)
  created_at    timestamptz NOT NULL,     -- ДАТА реплики
  theme_tags    text[],                   -- ТЕМАТИКА (enrichment-пасс)
  -- === Контент и обогащение ===
  author_hash   text,                     -- аноним. хеш автора (без PII)
  reply_to_msg  text,                     -- на какое сообщение отвечает (TG)
  text          text,
  lang          text,
  audience      text,                     -- турист | житель (enrichment)
  motivation    text,                     -- почему едет (enrichment, sparse)
  retention     text,                     -- житель: остаётся/уезжает (enrichment, sparse)
  sentiment     numeric,                  -- тональность (enrichment)
  relevant      boolean,                  -- фильтр релевантности (enrichment; = relevant_resident для resident-трека, обратн. совместимость)
  -- === Два зеркала (entity-bridge) ===
  track             text,                 -- resident | external — какое зеркало (провенанс сида)
  seed_entity       text,                 -- по какому слову/сущности затянута реплика (провенанс сбора)
  relevant_resident boolean,              -- зеркало ЖИТЕЛЬ: про городскую среду?
  relevant_external boolean,              -- зеркало ОБРАЗ/повод ехать (внешний трек; sparse)
  fetched_at    timestamptz DEFAULT now(),
  UNIQUE (source, community_id, source_msg_id)
);

CREATE INDEX IF NOT EXISTS ix_comments_meta  ON community_comments (city, source, created_at);
CREATE INDEX IF NOT EXISTS ix_comments_theme ON community_comments USING GIN (theme_tags);
CREATE INDEX IF NOT EXISTS ix_comments_enrich ON community_comments (relevant, audience);
