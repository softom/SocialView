#!/usr/bin/env bash
# deploy_live.sh — деплой live-сервера из Git (P0#2: «Git = источник истины»).
# Спека: вольт «Инфраструктура» § «Деплой и источник истины». Владелец скрипта — SV-Фундамент.
#
# Разворачивает КОНКРЕТНЫЙ commit кода `scripts/live/` на VPS (/opt/cube-app):
#   git archive REF → tar на сервер → БЭКАП текущего /opt/cube-app → оверлей кода → запись VERSION
#   → restart сервиса → healthcheck /api/health → при провале ОТКАТ из бэкапа → exit 1.
# Данные (cube_data.json, cube_reviews.json) НЕ в git и НЕ трогаются — деплой перезаписывает только код.
# Версию (commit) в /live/api/health отдаёт server.py, читая /opt/cube-app/VERSION — это делает SV-Подача.
#
# Запуск — на ПК (ssh на сервер), НЕ на сервере. Против прода — под GO Артёма.
#
# ⚠️ ASSUMPTIONS (сверить с SV-Аудит / реальным сервером до первого прогона):
#   • сервис `praktika-live.service`, путь `/opt/cube-app`, порт 8600, health `/api/health` (из [[Инфраструктура]]);
#   • деплой-файлы кода: server.py, cube_live.html, cp_admin.html, cp_models.py (последний — после мержа п.3);
#   • cp_models.py может отсутствовать в REF (напр. main до мержа п.3) → пропускаем (if -f), это ок.
#
# Конфиг — только env (секретов нет):
#   VPS_HOST, SSH_KEY  — как в backup_pull.sh
#   REF                — git-ref для деплоя (по умолч. HEAD текущей ветки; обычно origin/main)
#   KEEP_BACKUPS       — сколько pre-деплой бэкапов держать (по умолч. 5)
set -euo pipefail

: "${VPS_HOST:?VPS_HOST не задан}"
: "${SSH_KEY:?SSH_KEY (путь к ключу) не задан}"
REF="${REF:-HEAD}"
KEEP_BACKUPS="${KEEP_BACKUPS:-5}"

fail(){ echo "DEPLOY FAIL: $*" >&2; exit 1; }

# --- 0. локально: определить commit, собрать код из Git (источник истины) ---
git rev-parse --verify "$REF^{commit}" >/dev/null 2>&1 || fail "REF '$REF' не резолвится в commit"
COMMIT="$(git rev-parse "$REF")"
echo "деплой commit $COMMIT (ref $REF) → $VPS_HOST:/opt/cube-app"
TAR="$(mktemp "${TMPDIR:-/tmp}/sv_release.XXXXXX.tar")"
trap 'rm -f "$TAR"' EXIT
git archive --format=tar "$REF" scripts/live >"$TAR" || fail "git archive не собрал scripts/live"

SSH=(ssh -i "$SSH_KEY" -o BatchMode=yes -o ConnectTimeout=20 -o StrictHostKeyChecking=accept-new "root@$VPS_HOST")

# --- 1. доставить tar на сервер ---
"${SSH[@]}" 'cat > /tmp/sv_release.tar' <"$TAR" || fail "не удалось передать релиз на сервер"

# --- 2. серверная часть: бэкап → оверлей → VERSION → restart → healthcheck → откат ---
# F1: под локальным set -e `cmd; rc=$?` недостижим (выход на cmd) → оборачиваем в if/then/else.
if "${SSH[@]}" "COMMIT='$COMMIT' KEEP='$KEEP_BACKUPS' bash -s" <<'REMOTE'
set -euo pipefail
APP=/opt/cube-app; BAK=/opt/cube-app-backups; SVC=praktika-live.service
CODE="server.py cube_live.html cp_admin.html cp_models.py"
mkdir -p "$BAK"

# 2a. бэкап текущего /opt/cube-app целиком (вкл. данные) — точка отката
PRE="$BAK/pre_$(date -u +%Y%m%d_%H%M%S)_${COMMIT}.tgz"
tar czf "$PRE" -C "$APP" . || { echo "бэкап не создался — прерываю"; exit 1; }

# 2b. распаковать релиз в staging, ОВЕРЛЕЙ только код-файлов (данные не трогаем)
STG="$(mktemp -d)"; tar xf /tmp/sv_release.tar -C "$STG"
for f in $CODE; do
  if [ -f "$STG/scripts/live/$f" ]; then cp -f "$STG/scripts/live/$f" "$APP/$f"; fi
done
echo "$COMMIT" > "$APP/VERSION"
rm -rf "$STG" /tmp/sv_release.tar

# 2c. рестарт + healthcheck С РЕТРАЯМИ (F2: медленный старт сервиса ≠ повод откатывать хороший деплой)
health_ok(){
  local i
  for i in $(seq 1 10); do
    if curl -fsS -m 5 http://127.0.0.1:8600/api/health >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  return 1
}
systemctl restart "$SVC" || true   # F4: голый restart под set -e убил бы скрипт до отката → health_ok единственный арбитр
if health_ok; then
  echo "OK: развёрнут $COMMIT, health зелёный"
else
  echo "HEALTHCHECK FAIL (10с ретраев) → откат из $PRE" >&2
  tar xzf "$PRE" -C "$APP"
  systemctl restart "$SVC" || true
  exit 1
fi

# 2d. prune старых бэкапов (держим последние KEEP) — не валит деплой
prune_bak(){
  local files; mapfile -t files < <(ls -1t "$BAK"/pre_*.tgz 2>/dev/null)
  local i
  for (( i=${KEEP:-5}; i<${#files[@]}; i++ )); do rm -f -- "${files[i]}"; done
  return 0
}
prune_bak
REMOTE
then
  echo "ГОТОВО: $COMMIT в проде. Проверь https://2vhutemas.ru/live/api/health (version=$COMMIT — после правки server.py от SV-Подача)."
else
  fail "серверная часть упала (при HEALTHCHECK FAIL откат уже выполнен на сервере; см. вывод выше)"
fi
