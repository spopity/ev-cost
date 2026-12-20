#!/usr/bin/env bash
# Install or update the service; run as root from /opt/ev-cost. Keeps existing settings, token and data.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
[[ $EUID -eq 0 && $PWD == /opt/ev-cost ]] || { echo "run as root from /opt/ev-cost" >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Python 3.11 or newer needed" >&2; exit 1; }
id evcost >/dev/null 2>&1 || useradd --system --home-dir /var/lib/ev-cost --no-create-home --shell /usr/sbin/nologin evcost
install -d -m 750 -o evcost -g evcost /var/lib/ev-cost
install -d -m 750 -o root -g evcost /etc/ev-cost
[[ -f /etc/ev-cost/config.toml ]] || install -m 640 -o root -g evcost config.example.toml /etc/ev-cost/config.toml
chmod -R a+rX evcost static
install -m 644 ev-cost.service /etc/systemd/system/ev-cost.service
systemctl daemon-reload
systemctl enable --quiet ev-cost
systemctl restart ev-cost
port=$(python3 -c 'import tomllib; print(tomllib.load(open("/etc/ev-cost/config.toml","rb"))["web"]["port"])')
for _ in $(seq 15); do curl -fsS "http://127.0.0.1:$port/healthz" 2>/dev/null && { echo; exit 0; }; sleep 1; done
echo "not answering; see: journalctl -u ev-cost -n 50" >&2; exit 1
