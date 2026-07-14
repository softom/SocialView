# Деплой КП-UI — расширение live-сервера — ЧЕРНОВИК под апрув Артёма

> ⚠️ Не деплоить без явного GO (пишет в публичный контур: рестарт `praktika-live.service`).
> Владелец — сессия `КП-UI`. Интеграция сделана по `_MIRROR.md` (расширяем `server.py`, не плодим сервис).

## Что изменилось (аддитивно, куб не тронут)
- `scripts/live/server.py` — в существующий live-бэкенд (:8600, за Caddy `/live*`) добавлены:
  - GET `/api/cp/candidates` · `/api/cp/progress` · `/api/cp/whoami`
  - POST `/api/cp/decide` (`publics.sel_status` pending→approved|rejected) — **за auth + аудит**
  - страница GET `/cp` → `cp_admin.html`
  - срез необязательного префикса `/live` (для локального доступа без Caddy)
- `scripts/live/cp_admin.html` — экран «Кандидаты» (группы по городу, Принять/Отклонить, «принять/отклонить все») + вкладка «Прогресс» на `cp_discovery_progress`.
- Куб-роуты (`/`, `/api/cube.json`, `/api/health`) и генераторы — **без изменений**.

## Auth write — ДВА режима (§5б постановки), выбираешь деплоем
Единая логика в `_can_write()`:
- **`CP_WRITE_TOKEN` задан** → write требует заголовок `X-CP-Token: <token>` (IP игнорируется).
  Годится, если открываешь `/live/cp` **публично за Caddy**. Токен — в `/opt/praktika/.env`, не в Dropbox.
- **`CP_WRITE_TOKEN` пуст** → write только с `127.0.0.1` = **режим «только SSH-туннель»**;
  публичный Caddy-роут на `/cp` при этом **НЕ добавляем** (иначе Caddy проксирует с localhost и guard пропустит любого).

⚠️ Нельзя одновременно: пустой токен + публичный роут. Либо токен+Caddy, либо туннель без Caddy-роута на write.
Read-only (`/api/cp/progress`, `/api/cp/candidates`) можно отдавать публично — как куб.

## Деплой (под GO)
1. Сверить `server.py` с сервером (`_MIRROR.md`: истина — VPS; мог измениться):
   `scp root@<VPS>:/opt/cube-app/server.py /tmp/srv_now.py && diff …`
2. Скопировать:
   ```bash
   scp scripts/live/server.py     root@<VPS>:/opt/cube-app/server.py
   scp scripts/live/cp_admin.html root@<VPS>:/opt/cube-app/cp_admin.html
   ```
3. (режим токена) добавить в `/opt/praktika/.env`: `CP_WRITE_TOKEN=<секрет>`. (Аудит — в таблицу `praktika.cp_audit`, env не нужен.)
4. `sudo systemctl restart praktika-live.service && systemctl status praktika-live.service`
5. (режим токена) в Caddy — оставить существующий `/live*`; страница уже под ним (`/live/cp`).
   (режим туннеля) НЕ добавлять публичный роут; доступ: `ssh -L 8600:127.0.0.1:8600 …` → `http://127.0.0.1:8600/live/cp`.

## Проверка после деплоя
```bash
curl -s http://127.0.0.1:8600/api/cp/progress | head       # на сервере (localhost)
curl -s http://127.0.0.1:8600/api/cp/whoami                # {"auth":"token"|"tunnel", ...}
```
Экран «Кандидаты» наполнится после live-прогона `КП-Д1` (`cp_d1_discover.py`, пишет `publics.sel_status='pending'`; ждёт `VK_TOKEN`/TG-session). До этого корректно показывает «Нет пабликов на ревью».

## Локальный тест без БД
```bash
CP_DEMO=1 CP_BASE=scripts/live CP_PORT=8615 python scripts/live/server.py
# http://127.0.0.1:8615/live/cp  — синтетические кандидаты (Судак/Алейск), действия не пишут в БД
```

## Аудит
Каждый guarded-write пишет строку в таблицу **`praktika.cp_audit`** В ТОЙ ЖЕ ТРАНЗАКЦИИ, что и UPDATE
(контракт Фундамента `migrations/2026-07-13c_cp_audit.sql`; append-only, НЕ файл).
Поля: `actor · action(sel_approve|sel_reject) · target_type='public' · target_id=public_id · old_value → new_value · note=remote_ip`.
`actor=artem` по умолчанию (клик за auth = его разрешение); переопределяется env `CP_UI_ACTOR`.
Просмотр: `SELECT ts,actor,action,target_id,new_value,note FROM praktika.cp_audit ORDER BY ts DESC;`
