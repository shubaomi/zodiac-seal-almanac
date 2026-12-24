#!/usr/bin/env bash

set -euo pipefail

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
# Source before replacing program files. Keep one private pre-deploy archive.
# A failed attempt leaves pending intact for the next retry.
retention_prepare() {
  local app='zodiac-seal-almanac' mode=${RELEASE_RETENTION:-apply}
  local -a inputs=(zodiac-seal-almanac.html start.sh) files=()
  local name size free tmp
  ROLLBACK_SLOT=''
  if [[ "$PROD_DIR" != "/data/prod/$app" || "$mode" == off ]]; then
    echo "[retention] disabled or custom production path; skipping"
    return 0
  fi
  [[ "$(realpath -e "$PROD_DIR")" == "$PROD_DIR" ]] || return 1
  exec 8<"$PROD_DIR"
  flock -n 8 || { echo "Cannot acquire deployment lock" >&2; return 1; }
  local slot="/var/lib/hongrun-runtime-v1/$app"
  [[ "$(realpath -m "$slot")" == "$slot" ]] || return 1
  if [[ "$mode" == dry-run ]]; then
    echo "[retention] would snapshot ${inputs[*]} into $slot"
    return 0
  fi
  [[ "$mode" == apply ]] || return 1
  for name in /var/lib/hongrun-runtime-v1 "$slot"; do
    if [[ ! -e "$name" ]]; then mkdir -m 700 -- "$name"; fi
    [[ -d "$name" && ! -L "$name" && "$(stat -c '%u:%a' "$name")" == "$EUID:700" ]] || return 1
  done
  for name in "$slot/previous.tar.gz" "$slot/pending.tar.gz"; do
    [[ ! -L "$name" && ( ! -e "$name" || -f "$name" ) ]] || return 1
  done
  if [[ -f "$slot/pending.tar.gz" ]]; then
    tar -tzf "$slot/pending.tar.gz" >/dev/null
    echo "[retention] keeping pending recovery snapshot from interrupted deploy"
    ROLLBACK_SLOT="$slot"
    return 0
  fi
  if [[ ! -e "$PROD_DIR/${inputs[0]}" ]]; then
    echo "[retention] no previous build to capture"
    return 0
  fi
  for name in "${inputs[@]}"; do
    if [[ -e "$PROD_DIR/$name" ]]; then files+=("$name"); fi
  done
  # Reserve at least 1 GiB besides the estimated uncompressed archive.
  size="$(cd "$PROD_DIR" && du -scB1 --apparent-size -- "${files[@]}" | tail -1 | cut -f1)"
  free="$(df -B1 --output=avail "$slot" | tail -1)"
  if (( free < 1073741824 + size * 2 )); then
    echo "[retention] insufficient room for rollback; stopping before replacement" >&2
    return 1
  fi
  tmp="$(mktemp "$slot/.snapshot.XXXXXXXX")"
  if ! tar --one-file-system --exclude='.env*' --exclude='.next/cache' \
      --exclude='public/audio' --exclude='uploads' --exclude='*.sqlite*' --exclude='*.db' \
      --exclude='logs' --exclude='backups' --exclude='*.log' \
      -czf "$tmp" -C "$PROD_DIR" -- "${files[@]}" || ! tar -tzf "$tmp" >/dev/null; then
    rm -f -- "$tmp"
    echo "[retention] cannot verify rollback archive; stopping before replacement" >&2
    return 1
  fi
  mv -T -- "$tmp" "$slot/pending.tar.gz"
  ROLLBACK_SLOT="$slot"
  echo "[retention] rollback staged: $slot/pending.tar.gz"
}

retention_accept() {
  [[ -n "$ROLLBACK_SLOT" ]] || return 0
  if [[ "$(realpath -e "$ROLLBACK_SLOT")" == "$ROLLBACK_SLOT" &&
        ! -L "$ROLLBACK_SLOT/pending.tar.gz" && -f "$ROLLBACK_SLOT/pending.tar.gz" ]] &&
      mv -T -- "$ROLLBACK_SLOT/pending.tar.gz" "$ROLLBACK_SLOT/previous.tar.gz"; then
    echo "[retention] rollback: $ROLLBACK_SLOT/previous.tar.gz"
  else
    echo "[retention] cannot rotate snapshot; inspect $ROLLBACK_SLOT" >&2
  fi
}
retention_prepare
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
  retention_accept
else
  echo "[retention] HTTP not verified; keeping pending and previous snapshots" >&2
  exit 1
fi

echo "Deployment complete"
echo "Local service: http://127.0.0.1:$PORT/zodiac-seal-almanac.html"
echo "Public URL after separate edge configuration: https://shengxiao.hihongrun.com/"
