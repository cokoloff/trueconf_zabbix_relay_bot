#!/usr/bin/env bash
# Локальный запуск бота на ИЗОЛИРОВАННЫХ данных.
#
# Зачем: боевые файлы (bot_state.json, bot_delivered.json, bot_metrics.json)
# нельзя трогать при проверках — иначе тестовые уведомления попадут в рабочие
# чаты, а реестр доставки забьётся мусором.
#
# Скрипт подставляет ВСЕ пути к файлам состояния на отдельные копии
# в каталоге .testdata и запускает бота на свободном порту.
#
# Использование:
#   bash scripts/run_local_test.sh              # порт 18080
#   bash scripts/run_local_test.sh 18081        # свой порт

set -euo pipefail

PORT="${1:-18080}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="$ROOT/.testdata"

cd "$ROOT"
mkdir -p "$DATA"

# Копия состояния боевого бота — чтобы каналы были те же, но файл свой
if [[ ! -f "$DATA/bot_state.json" && -f "bot_state.json" ]]; then
    cp bot_state.json "$DATA/bot_state.json"
    echo "Состояние скопировано: bot_state.json -> .testdata/"
fi

# Все пути — в .testdata. Ни один боевой файл не затрагивается.
export STATE_FILE="$DATA/bot_state.json"
export TOKEN_FILE="$DATA/bot_token.json"
export OUTBOX_FILE="$DATA/bot_outbox.json"
export METRICS_FILE="$DATA/bot_metrics.json"
export DELIVERED_FILE="$DATA/bot_delivered.json"
export BACKUP_DIR="$DATA/backups"
export LOG_DIR="$DATA/logs"
export LOCAL_ADMIN_PASSWORD_FILE="$DATA/local-admin-password.txt"

export WEB_SERVER_PORT="$PORT"
export WEBUI_AUTH="none"
export METRICS_ENABLED="false"
export BACKUP_ENABLED="false"
export DEBUG_MODE="true"

echo "Изолированный запуск"
echo "  данные : .testdata/"
echo "  порт   : $PORT"
echo "  URL    : http://127.0.0.1:$PORT"
echo ""
echo "Проверка батча:"
echo "  curl -X POST \"http://127.0.0.1:$PORT/v2/webhook?channel=default\" \\"
echo "       -H 'Content-Type: application/json' -d @batch.json"
echo ""

python bot_multy.py
