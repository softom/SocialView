# scripts/ — коллектор соцсетей (Практика 2026)

Backfill комментариев Telegram → `praktika.community_comments`. Дизайн источника — вики `Данные/Источники/Telegram.md`, инфра — `Инфраструктура.md`.

**Где крутится (прод):** на сервере Selectel в `/opt/praktika` (venv). Telegram с RU-сервера — через **SOCKS-прокси** (`TG_PROXY=<PROXY_HOST:PORT>`, пакет `python-socks`). БД — `localhost:5432` (без туннеля). Автоматизация: `praktika-collect.timer` (ежедневно 04:30 UTC) + `collect.sh`.

## Команды (`tg_backfill.py`)
| Команда | Что делает | БД | TG |
|---|---|---|---|
| `--login --phone +7… [--code N] [--password 2FA]` | двухшаговая авторизация | — | ✔ |
| `--discover` | искать паблики по 3 городам → `discovered_candidates.json` | — | ✔ |
| `--find "терм1,терм2"` | сырой поиск сообществ (родительские/travel) | — | ✔ |
| `--linked "@a,@b"` | найти привязанные обсуждения каналов (комментарии) | — | ✔ |
| `--inspect "@a,@b"` | описание + свежие посты (город vs тёзка) | — | ✔ |
| `--init-db` | применить `schema.sql` (создать `praktika.*`) | ✔ | — |
| `--backfill …` | собрать в БД (см. ниже) | ✔ | ✔ |
| `--stats [--html PATH]` | мини-UI «жизни» (терминал / HTML-дашборд) | ✔ | — |

### `--backfill`
```bash
# по явным чатам (город — метка):
--backfill --city Рыбное --chats "@rybnoechatt,@RybnoeNet" --days 1825
# привязанное обсуждение канала (комментарии = много авторов):
--backfill --city Рыбное --chats "linked:@ribnovskiiraion" --days 1825
# mention-mining (только сообщения с ключом; внутри крупных пабликов):
--backfill --city Михайлов --chats "@topor_rzn,linked:@topor_rzn" --keyword "Михайловский" --days 1825
# по папкам Telegram (если заданы в city_folders.json) — без --chats
--backfill --days 1825
```
- Окно: `--days N` (по умолч. **1825 ≈ 5 лет**) или `--since YYYY-MM-DD`.
- `linked:@канал` — резолвит группу-обсуждение на лету. `--keyword` — серверный `search` внутри сообщества.
- Идемпотентно: `ON CONFLICT (source, community_id, source_msg_id)`.

## Дизамбигуация омонимов
Михайлов = фамилия, Рыбное = блюдо. Поэтому: районные каналы (`@ribnovskiiraion`) + точные ключи (`Михайловский`, `Михайлове`, не сырое `Михайлов`). Финальная чистка — флаг `relevant` в enrich (см. `Данные/Обогащение — enrich (постановка).md`).

## Доступ к БД
- **На сервере:** `localhost:5432` (в `/opt/praktika/.env`).
- **С ПК:** SSH-туннель → `127.0.0.1:15432`:
  ```bash
  ssh -i ".../<SSH_KEY>" -N -L 15432:127.0.0.1:5432 root@<VPS_IP> &
  export DATABASE_URL="postgresql://praktika:<PASS>@127.0.0.1:15432/praktika?sslmode=disable"
  ```
Пароль `praktika` — в `secrets.env` + серверный `/root/praktika_db.env` (в Dropbox нет).

## Что заполняется
- **Ingest (сейчас):** `city · source · created_at · text · author_hash · source_msg_id` + `communities`.
- **enrich (отд. сессия):** `theme_tags · audience · motivation · retention · sentiment · relevant`. Backfill оставляет их NULL.

## Приватность
Автор — только `author_hash` (sha256+соль), без PII. Только публичные чаты. `.env`, `*.session` — не коммитить.

## Git-гигиена (репозиторий ПУБЛИЧНЫЙ)
Код в публичном репо `github.com/softom/SocialView` — всё видно миру. Правила:
- **Секреты — только в `scripts/.env`** (в git исключён; шаблон — `.env.example`). Никаких токенов/паролей/ключей/сессий в коде.
- **`.gitignore` — allowlist:** трекаются только `scripts/` + `Данные/`. Вика, `MEDIA/`, `.obsidian/`, `.claude/`, `.env`, `*.session` — нет.
- **Инфра-детали — плейсхолдеры** (`<VPS_IP>`, `<PROXY_HOST:PORT>`, `<SSH_KEY>`, `<PASS>`). Реальные адреса/ключи — в вики `Инфраструктура.md` (Dropbox, вне git).
- **Перед каждым пушем — быстрая проверка:**
  ```bash
  git ls-files | grep -iE '(^|/)\.env$'                        # ТОЛЬКО .env.example
  git grep -nE '([0-9]{1,3}\.){3}[0-9]{1,3}|PRIVATE KEY|_TOKEN=|_KEY=[A-Za-z0-9]'  # IP/ключи/токены
  ```
- **Если секрет всё же закоммичен:** удалить в новом коммите НЕ достаточно — он в истории. До пуша: `git filter-repo` + ротация секрета. Если уже запушен — секрет считать **скомпрометированным** (ротировать немедленно).
