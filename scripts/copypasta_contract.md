# Контракт трека «Копипаста» — v1 (заморожен КП-Фундамент, 2026-07-13)

> Единый межсессионный контракт для `КП-Д1/Д2/Д3/UI/Анализ`. **Меняет только `КП-Фундамент`** (владелец DDL и форматов). Правка после заморозки — заявка через Шину (постановка §9), не самовольно. Постановка: [[Копипаста — природа и масштаб (постановка)]].
> ⛔ Перед решением — читать §8 постановки (ранние выводы + правила).

## Таблицы (namespace: отдельные, core не трогаем)
DDL — `scripts/migrations/2026-07-13_copypasta.sql`. Все аддитивно, `IF NOT EXISTS`.

### `panel_clusters` — кластеры сбора (конфиг, читается демонами каждый прогон)
`cluster_id` · `region` · `fo` (федеральный округ) · `enabled bool` (по умолч. false; включает `КП-UI`) · `source manual|lead` · `note` · `created_at`.

### `panel_cities` — города панели (конфиг + очередь лидов)
`city_id` · `city` · `region` · `cluster_id`→clusters · `population` · `unit_level` · `status candidate|pending|active|paused` · `source manual|lead` · `lead_from_text_id`→texts (какой текст навёл лид) · `created_at`. UNIQUE(`city`,`region`).
- Демоны собирают только `status=active`. Лиды от Д3 падают как `candidate`; активирует Артём (UI, HP4).

### `publics` — паблики с гео-меткой
`public_id` · `platform vk|tg|ok` · `ext_id` · `name` · `url` · `geo_class city|district|region|federal|franchise|thematic|unknown` · `geo_city` · `geo_region` · `geo_signature jsonb` (частоты топонимов) · `franchise_family` (напр. «топор») · `status needs_geo|geo_done` · `first_seen` · `last_seen`. UNIQUE(`platform`,`ext_id`).

### `copypasta_texts` — канон текстов копипасты
`text_id` · `norm_md5 char(32)` UNIQUE · `text_sample` · `first_seen` · `city_count` · `public_count` · `scale city|district|region|interregion|federal` (**нижняя граница**, §2 постановки) · `kind official|farm|political|organic|unknown` · `sync_flag bool` (≤2 дня) · `to_trace bool` (кандидат для Д2) · `created_at`. Эмбеддинг — фаза 2 (см. «Дедуп»).

### `sightings` — встречаемость текст × паблик × дата
`sighting_id` · `text_id`→texts · `public_id`→publics · `posted_at` · `city` (резолв) · `source_scope panel|external` (panel=Д1, external=Д2) · `author_hash`. UNIQUE(`text_id`,`public_id`,`posted_at`).

### `cp_audit` — аудит write-действий UI (миграция `2026-07-13c`)
`audit_id` · `ts` · `actor` (личность за auth) · `action` (sel_approve|sel_reject|cluster_enable|…) · `target_type public|cluster|city` · `target_id` · `old_value` · `new_value` · `note`.
**Правило (для `КП-UI`):** каждый guarded-write пишет строку аудита **В ТОЙ ЖЕ ТРАНЗАКЦИИ** (UPDATE + INSERT cp_audit → один COMMIT), иначе аудит разойдётся с состоянием. Append-only (без UPDATE/DELETE). Решение Фундамента: таблица, НЕ файл (атомарно, запрашиваемо, в бэкапе БД).

## Общая либа `scripts/copypasta_lib.py` (единая для всех — не дублировать)
- `normalize(text) -> str` — трим, схлоп пробелов, срез эмодзи-хвостов/ссылок-utm, lower. **Одна реализация для всех сессий** (иначе md5 разойдутся).
- `norm_md5(text) -> str` — md5 от `normalize`. Дедуп **глобальный** (не per-city — урок 2026-07-13).
- `is_sync(dates, window_days=2) -> bool` — маркер синхронной рассылки.
- `geo_signature(posts) -> dict` — частоты топонимов из справочника `Данные/города_РФ.csv` (для Д3).
- `embed(texts) -> vectors` — Polza, пиненая модель (фаза 2, near-dup).

## Дедуп / near-dup (порядок ввода)
- **v1 (Фундамент+Д1):** точный `norm_md5` + `pg_trgm` similarity (лёгкое, без pgvector).
- **Фаза 2 (под апрув):** семантический near-dup — pgvector-колонка в `copypasta_texts`, порог косинуса **откалибровать на известных 2250** (ground truth). Отдельная миграция.

## Пороги (v1, калибруются)
- `to_trace`: `city_count ≥ 2` в панели ИЛИ `sync_flag=true` при `public_count ≥ 3`.
- `sync_flag`: разброс дат первых публикаций ≤ 2 дней.
- Метка `scale` — по со-встречаемости уровней (постановка §2); всегда **нижняя граница**.

## Сигналы Шины (HP-хэндоверы, постановка §9)
- HP0 «контракт v1 заморожен» (этот файл + миграция + либа + `города_РФ.csv` + засев кластеров).
- HP1 «детект-партия N готова, порог=…» — `КП-Д1`→`КП-Д2`.
- HP2 «трейс-партия: +M пабликов на гео» — `КП-Д2`→`КП-Д3`.
- HP3 «гео готово; лидов-кандидатов: K» — `КП-Д3`→`КП-Д1`+`Анализ`+`UI`.

## Границы (жёсткие)
- Демоны схему **читают**, не альтерят. Правка схемы → Фундамент.
- Write в контур (DDL-apply, backfill, деплой, активация кластера) — явный апрув Артёма ([[Правила работы (Claude ⇄ Артём)]]); клик в защищённом UI = апрув.
- Панель ≠ ядро (`city_places.json` не трогаем). Панель ≠ snowball по метрикам (постановка §5а).
