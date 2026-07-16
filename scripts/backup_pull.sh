#!/usr/bin/env bash
# backup_pull.sh — ПК-side бэкап БД praktika (Путь А). Спека: вольт «Резервное копирование БД».
#
# Поток: ssh на VPS → pg_dump -Fc (внутри supa_db) → пишем во ВРЕМЕННЫЙ .part в папке бэкапов →
#        verify (размер + pg_restore --list) → атомарный mv в финальный .dump → prune 7+4 → last-success.
# Шифрования нет (решение Артёма 2026-07-14: данные в основном публичные, Dropbox приватный).
# На VPS ничего не оседает (2GB-диск). Серверных секретов нет: SSH-ключ существующий; пароль БД —
# из root-only /root/praktika_db.env НА СЕРВЕРЕ (не передаётся, не в скрипте).
#
# Запуск — на ПК по расписанию (Windows Task Scheduler / cron в git-bash), НЕ на сервере.
# Restore-test (ежемесячно, лучше на другом хосте): pg_restore -d <scratch_db> praktika_<STAMP>.dump
#
# Конфиг — только через env (секретов в файле нет):
#   VPS_HOST     хост сервера (напр. 178.72.152.16)
#   SSH_KEY      путь к приватному SSH-ключу
#   BACKUP_DIR   папка внутри Dropbox под бэкапы
#   DB_CONTAINER docker-контейнер Postgres (по умолч. supa_db)
#   SERVER_ENV   root-only env на сервере с PRAKTIKA_DB_USER/PASS/NAME (по умолч. /root/praktika_db.env)
#   SIZE_MIN     порог размера дампа, байт (по умолч. 1000000) — защита от 0-байтного дампа
set -euo pipefail

: "${VPS_HOST:?VPS_HOST не задан}"
: "${SSH_KEY:?SSH_KEY (путь к ключу) не задан}"
: "${BACKUP_DIR:?BACKUP_DIR (папка Dropbox) не задан}"
DB_CONTAINER="${DB_CONTAINER:-supa_db}"
SERVER_ENV="${SERVER_ENV:-/root/praktika_db.env}"
SIZE_MIN="${SIZE_MIN:-1000000}"

STAMP="$(date -u +%Y%m%d_%H%M%S)"
mkdir -p "$BACKUP_DIR"
LOG="$BACKUP_DIR/last-success.log"      # видимый timestamp последнего успеха (для дашборда/мониторинга)
JOURNAL="$BACKUP_DIR/backup.log"        # полный лог (успех+провал)
PART="$BACKUP_DIR/praktika_${STAMP}.dump.part"   # незавершённый дамп (Dropbox не примет за финал)
OUT="$BACKUP_DIR/praktika_${STAMP}.dump"
trap 'rm -f "$PART"' EXIT               # провал/прерывание → недоделанный .part не остаётся

fail(){ echo "$(date -u +%FT%TZ) FAIL: $*" | tee -a "$JOURNAL" >&2; exit 1; }
filesize(){ stat -c%s "$1" 2>/dev/null || stat -f%z "$1"; }   # GNU || BSD

# --- 1. дамп на сервере → .part в папке бэкапов (пароль читается из SERVER_ENV НА СЕРВЕРЕ) ---
# shellcheck disable=SC2029  # переменные раскрываются на сервере намеренно (внутри одинарных кавычек)
REMOTE='set -a; . '"$SERVER_ENV"' 2>/dev/null || true; '\
'docker exec -e PGPASSWORD="$PRAKTIKA_DB_PASS" '"$DB_CONTAINER"' '\
'pg_dump -Fc -U "$PRAKTIKA_DB_USER" -h 127.0.0.1 "$PRAKTIKA_DB_NAME"'
ssh -i "$SSH_KEY" -o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=accept-new \
    "root@$VPS_HOST" "$REMOTE" >"$PART" || fail "ssh/pg_dump вернул ошибку"

# --- 2. ВЕРИФИКАЦИЯ до ротации (fail-safe: битый дамп не должен затирать хороший) ---
SIZE="$(filesize "$PART")"
[ "${SIZE:-0}" -ge "$SIZE_MIN" ] || fail "дамп подозрительно мал: ${SIZE:-0} < $SIZE_MIN байт"
pg_restore --list "$PART" >/dev/null 2>&1 || fail "pg_restore --list не распарсил дамп (формат -Fc битый)"

# --- 3. АТОМАРНАЯ публикация: rename .part → .dump в той же папке (Dropbox синкает только целый) ---
mv -f "$PART" "$OUT" || fail "не удалось переименовать .part → .dump"

# --- 4. РОТАЦИЯ только после успешного нового дампа (7 daily + 4 weekly) ---
prune_backups(){
  local files; mapfile -t files < <(cd "$BACKUP_DIR" && ls -1 praktika_*.dump 2>/dev/null | sort)
  local n=${#files[@]}; (( n <= 7 )) && return 0
  declare -A keep
  local f
  for f in "${files[@]: -7}"; do keep["$f"]=1; done          # daily: 7 новейших
  local weeks_kept=0; declare -A wk_seen
  local i d wk
  for (( i=n-8; i>=0; i-- )); do                              # weekly: новейший на каждую из 4 недель
    (( weeks_kept >= 4 )) && break
    f="${files[i]}"; d="${f#praktika_}"; d="${d:0:8}"
    wk="$(date -d "$d" +%G-%V 2>/dev/null || echo "$d")"
    if [ -z "${wk_seen[$wk]:-}" ]; then wk_seen[$wk]=1; keep["$f"]=1; ((++weeks_kept)); fi
  done
  for f in "${files[@]}"; do
    if [ -z "${keep[$f]:-}" ]; then rm -f -- "$BACKUP_DIR/$f"; fi
  done
  return 0   # prune никогда не валит скрипт (иначе set -e убьёт до last-success)
}
prune_backups

# --- 5. last-success (видимый маркер + журнал) ---
echo "$(date -u +%FT%TZ) OK $(basename "$OUT") ${SIZE}B" | tee "$LOG" >>"$JOURNAL"
