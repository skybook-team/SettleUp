#!/usr/bin/env bash
# One-shot install for Raspberry Pi OS: venv, config, systemd, start.
# Usage:
#   cd ps5-stock-watcher && ./install.sh
# Optional:
#   PS5_WATCHER_EMAIL_PASSWORD='your-app-password' ./install.sh
#   PS5_WATCHER_TO='you@example.com' ./install.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
USER_NAME="$(id -un)"
HOME_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)"
INSTALL_DIR="${PS5_WATCHER_DIR:-$ROOT}"
SERVICE_NAME="ps5-stock-watcher"
ENV_FILE="$INSTALL_DIR/.env"
UNIT_PATH="/etc/systemd/system/${SERVICE_NAME}.service"

DEFAULT_TO="${PS5_WATCHER_TO:-kevinmistry11@gmail.com}"
DEFAULT_FROM="${PS5_WATCHER_FROM:-kevinmistry11@gmail.com}"

echo "==> Installing PS5 stock watcher into $INSTALL_DIR (user=$USER_NAME)"

cd "$INSTALL_DIR"

if ! command -v python3 >/dev/null; then
  echo "python3 is required" >&2
  exit 1
fi

# System packages (best-effort; may need sudo)
if command -v apt-get >/dev/null; then
  if [ "$(id -u)" -eq 0 ]; then
    apt-get update -y
    apt-get install -y python3-venv python3-pip
  elif command -v sudo >/dev/null; then
    sudo apt-get update -y
    sudo apt-get install -y python3-venv python3-pip
  fi
fi

python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

mkdir -p logs state

if [ ! -f config.json ]; then
  python3 - "$DEFAULT_TO" "$DEFAULT_FROM" <<'PY'
import json, sys
from pathlib import Path
to_addr, from_addr = sys.argv[1], sys.argv[2]
cfg = json.loads(Path("config.example.json").read_text(encoding="utf-8"))
cfg["email"]["enabled"] = True
cfg["email"]["backend"] = "smtp"
cfg["email"]["username"] = from_addr
cfg["email"]["from_address"] = from_addr
cfg["email"]["to_addresses"] = [to_addr]
# Keep password out of config.json — use .env / EnvironmentFile
cfg["email"]["password"] = ""
Path("config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
print(f"Wrote config.json (alerts -> {to_addr})")
PY
else
  echo "Keeping existing config.json"
fi

PASSWORD="${PS5_WATCHER_EMAIL_PASSWORD:-}"
if [ -z "$PASSWORD" ] && [ -t 0 ]; then
  echo
  echo "Enter Gmail App Password (or SMTP password) for $DEFAULT_FROM."
  echo "Create one at: https://myaccount.google.com/apppasswords"
  read -r -s -p "Password (input hidden): " PASSWORD
  echo
fi

if [ -n "$PASSWORD" ]; then
  umask 077
  cat > "$ENV_FILE" <<EOF
PS5_WATCHER_EMAIL_PASSWORD=$PASSWORD
EOF
  chmod 600 "$ENV_FILE"
  echo "Wrote $ENV_FILE (mode 600)"
else
  echo "WARN: No SMTP password provided. Service will install but cannot email until"
  echo "      you put PS5_WATCHER_EMAIL_PASSWORD in $ENV_FILE and restart the service."
  umask 077
  if [ ! -f "$ENV_FILE" ]; then
    cat > "$ENV_FILE" <<EOF
# PS5_WATCHER_EMAIL_PASSWORD=your-app-password-here
EOF
    chmod 600 "$ENV_FILE"
  fi
fi

UNIT_CONTENT=$(cat <<EOF
[Unit]
Description=PS5 stock watcher (Walmart + Amazon, watch-and-alert only)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER_NAME
Group=$USER_NAME
WorkingDirectory=$INSTALL_DIR
EnvironmentFile=-$ENV_FILE
ExecStart=$INSTALL_DIR/.venv/bin/python $INSTALL_DIR/ps5_watcher.py --config $INSTALL_DIR/config.json
Restart=always
RestartSec=15
Nice=10
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$INSTALL_DIR/logs $INSTALL_DIR/state

[Install]
WantedBy=multi-user.target
EOF
)

if [ "$(id -u)" -eq 0 ]; then
  printf '%s\n' "$UNIT_CONTENT" > "$UNIT_PATH"
  systemctl daemon-reload
  systemctl enable --now "$SERVICE_NAME"
  systemctl --no-pager --full status "$SERVICE_NAME" || true
elif command -v sudo >/dev/null; then
  printf '%s\n' "$UNIT_CONTENT" | sudo tee "$UNIT_PATH" >/dev/null
  sudo systemctl daemon-reload
  sudo systemctl enable --now "$SERVICE_NAME"
  sudo systemctl --no-pager --full status "$SERVICE_NAME" || true
else
  echo "No sudo — wrote unit content to systemd/${SERVICE_NAME}.service.generated"
  printf '%s\n' "$UNIT_CONTENT" > "$INSTALL_DIR/systemd/${SERVICE_NAME}.service.generated"
  echo "Start manually: $INSTALL_DIR/.venv/bin/python $INSTALL_DIR/ps5_watcher.py --config $INSTALL_DIR/config.json"
  nohup "$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/ps5_watcher.py" --config "$INSTALL_DIR/config.json" \
    >>"$INSTALL_DIR/logs/ps5-watcher.stdout.log" 2>&1 &
  echo $! > "$INSTALL_DIR/state/watcher.pid"
  echo "Started in background PID $(cat "$INSTALL_DIR/state/watcher.pid")"
fi

echo
echo "==> Done. Watcher is set to start on boot and restart after crashes."
echo "    Logs: journalctl -u $SERVICE_NAME -f"
echo "       or: tail -f $INSTALL_DIR/logs/ps5-watcher.log"
