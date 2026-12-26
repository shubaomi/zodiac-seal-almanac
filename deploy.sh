#!/usr/bin/env bash

set -euo pipefail

# Use the original command and arguments; nested acceptance runs share the same transaction.
hr_ops="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/./ops" && pwd -P)"
if [[ "${1:-}" == --build-only ]]; then
  shift
  exec python3 -IB "$hr_ops/build_only.py" "$@"
fi
if (( $# )); then
  echo "Expected --build-only ACTION SHA, or no arguments for full deployment." >&2
  exit 2
fi
if [[ "${PROD_DIR:-/data/prod/zodiac-seal-almanac}" == /data/prod/zodiac-seal-almanac && -z "${HR_RELEASE_ID:-}" ]]; then
  exec python3 -IB "$hr_ops/recovery.py" run "${BASH_SOURCE[0]}" "$@"
fi


SOURCE_FILE="${SOURCE_FILE:-$PWD/zodiac-seal-almanac.html}"
PROD_DIR="${PROD_DIR:-/data/prod/zodiac-seal-almanac}"
APP_NAME="${APP_NAME:-zodiac-seal-almanac}"
PORT="${PORT:-8083}"

if [[ ! -f "$SOURCE_FILE" ]]; then
  echo "Source file not found: $SOURCE_FILE" >&2
  exit 1
fi

command -v python3 >/dev/null 2>&1 || {
  echo "python3 is required" >&2
  exit 1
}

command -v pm2 >/dev/null 2>&1 || {
  echo "pm2 is required" >&2
  exit 1
}

echo "[1/4] Preparing $PROD_DIR"
# Only the canonical production tree may register or retire builds.
release_ticket=
if [[ "$PROD_DIR" == "/data/prod"/zodiac-seal-almanac ]]; then
  release_guard="$(dirname "$(realpath "$0")")/ops/release_guard.py"
  exec 7<"$(dirname "$release_guard")"
  flock -n 7 || { echo "Deployment guard busy" >&2; exit 1; }
  release_ticket="$(python3 -I "$release_guard" begin main)" || exit 1
  [[ -n "$release_ticket" ]] || exit 1
fi

install -d -m 0755 "$PROD_DIR"

echo "[2/4] Installing zodiac-seal-almanac.html"
if [[ -n "${HR_RELEASE_ID:-}" ]]; then python3 -IB "$hr_ops/recovery.py" arm; fi
install -m 0644 "$SOURCE_FILE" "$PROD_DIR/zodiac-seal-almanac.html"

echo "[3/4] Starting static service on 127.0.0.1:$PORT"
cat > "$PROD_DIR/start.sh" <<SCRIPT
#!/usr/bin/env bash
set -euo pipefail
cd "$PROD_DIR"
exec python3 -m http.server "$PORT" --bind 127.0.0.1
SCRIPT
chmod 0755 "$PROD_DIR/start.sh"

pm2 delete "$APP_NAME" >/dev/null 2>&1 || true
pm2 start "$PROD_DIR/start.sh" --name "$APP_NAME"

echo "[4/4] Saving PM2 process list"
pm2 save
if curl -fsS --retry 8 --retry-delay 1 --retry-connrefused --max-time 5 "http://127.0.0.1:${PORT}/zodiac-seal-almanac.html" >/dev/null; then
  if [[ -n "$release_ticket" ]]; then
    python3 -I "$release_guard" finish "$release_ticket" "$PROD_DIR" || exit $?
  fi
else
  echo "[retention] HTTP not verified; keeping pending and previous snapshots" >&2
  exit 1
fi

echo "Deployment complete"
echo "Local service: http://127.0.0.1:$PORT/zodiac-seal-almanac.html"
echo "Public URL after separate edge configuration: https://shengxiao.hihongrun.com/"
