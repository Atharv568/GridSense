#!/bin/bash
set -euo pipefail
if [[ $(id -u) -eq 0 ]]; then echo 'Run as your normal Pi user: bash install_service.sh'; exit 1; fi
DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
USER_NAME="$(id -un)"
PYTHON="$(command -v python3)"
# The service unit uses quoted absolute paths; disallow special systemd expansion characters.
if [[ "$DIR" == *'"'* || "$DIR" == *'%'* || "$DIR" == *'\'* || "$DIR" == *$'\n'* ]]; then echo 'Move GridSense-Pro to a simple directory path first.'; exit 1; fi
if ! "$PYTHON" -c 'import sys, sqlite3; assert sys.version_info >= (3,9)'; then echo 'Python 3.9+ with SQLite required.'; exit 1; fi
mkdir -p "$DIR/data"
UNIT=$(mktemp)
trap 'rm -f "$UNIT"' EXIT
cat > "$UNIT" <<EOF2
[Unit]
Description=GridSense Pro local energy simulation server
After=network.target

[Service]
Type=simple
User=$USER_NAME
WorkingDirectory="$DIR"
ExecStart="$PYTHON" "$DIR/app.py" --host 0.0.0.0 --port 8080
Restart=on-failure
RestartSec=3
Environment=PYTHONUNBUFFERED=1
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF2
sudo install -m 644 "$UNIT" /etc/systemd/system/gridsense.service
sudo systemctl daemon-reload
sudo systemctl enable gridsense.service
sudo systemctl restart gridsense.service
sudo systemctl status gridsense.service --no-pager
