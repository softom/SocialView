# scripts/live/ — ЗЕРКАЛО кода live-сервера (read-only копия с VPS)

> Снято с сервера 2026-07-13 (`КП-Фундамент`), чтобы сессии видели код (раньше он жил ТОЛЬКО на VPS — блокер для `КП-UI`). **Истина — сервер.** Правки здесь → деплой обратно `scp` + рестарт сервиса **под явный GO Артёма**. Перед правкой — сверить с сервером (мог измениться).

## Провенанс
| Файл здесь | Источник на VPS `<VPS_IP>` | Что это |
|---|---|---|
| `server.py` | `/opt/cube-app/server.py` | live-бэкенд (stdlib `http.server` + psycopg2), сервис `praktika-live.service` :8600 за Caddy `/live*` |
| `cube_live.html` | `/opt/cube-app/cube_live.html` | фронт живого куба (данные тянет с `/live/api/cube.json`) |
| `gen_cube.py` | `/opt/praktika/cube/gen_cube.py` | генератор СТАТИЧНОГО куба (`praktika-cube.timer` 05:30 UTC) |
| `cube_template.html` | `/opt/praktika/cube/cube_template.html` | шаблон статик-куба |
Не тянули: `cube_data.json`, `cube_reviews.json` (снимки данных, 856 КБ) — коду не нужны.

## Как устроен `server.py` (для `КП-UI`)
- `BASE=/opt/cube-app`, `ENV=/opt/praktika/.env` → `DATABASE_URL` (сервер коннектится к **localhost** БД, без туннеля — он на том же VPS).
- Порт `127.0.0.1:8600`, кэш `TTL=600s`, за Caddy `handle_path /live*`.
- Роуты `do_GET`: `""`→`cube_live.html`; `/api/cube.json`→агрегаты; `/api/health`.
- ⚠️ **Только GET. Нет `do_POST`. Нет аутентификации** (публичный read-only).

## Что добавляет `КП-UI` (расширение, не переписывание)
1. **GET-эндпоинты** (тот же паттерн): `/api/panel.json` (из `panel_clusters`/`panel_cities`/view `cp_discovery_progress`), `/api/publics.json` (`publics WHERE sel_status='pending'` по `discovered_for`).
2. **Новая страница** `cp_admin.html` (или вкладка) — панель/кандидаты/прогресс.
3. **WRITE-роуты `do_POST`** — `sel_status` (Принять/Отклонить), `panel_cities.status` (актив лида), `panel_clusters.enabled`. **Обязателен auth-гейт** (сайт публичен): токен из `/opt/praktika/.env` в заголовке ИЛИ Caddy `basic_auth` на write-подпути + **аудит-лог** (кто/когда/что). Клик за auth = апрув Артёма (§5б постановки).
4. **0 новых зависимостей** (stdlib + psycopg2), `MemoryMax=300M` — как сейчас.

## Разработка vs деплой
- **Разработка** локально: `DATABASE_URL` через SSH-туннель (`127.0.0.1:15432`); запускать server.py с локальным `.env`/портом.
- **Деплой**: `scp` в `/opt/cube-app/` + `systemctl restart praktika-live.service` — **под GO Артёма** (публичный контур).
