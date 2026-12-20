#!/usr/bin/env bash
# Ask for the Home Assistant token (hidden), check it and store it for the service. Run as root.
set -euo pipefail
url=$(python3 -c 'import tomllib; print(tomllib.load(open("/etc/ev-cost/config.toml","rb"))["homeassistant"]["url"])')
read -r -s -p "Paste the Home Assistant token and press Enter: " token; echo
token=$(tr -d '[:space:]' <<<"$token")
code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' -H @- "$url/api/" <<<"Authorization: Bearer $token" || true)
[[ $code == 200 ]] || { echo "Home Assistant didn't accept it (answer: $code). Nothing was saved." >&2; exit 1; }
umask 077
printf '%s\n' "$token" > /etc/ev-cost/token.new
chown root:evcost /etc/ev-cost/token.new; chmod 640 /etc/ev-cost/token.new
mv /etc/ev-cost/token.new /etc/ev-cost/token
echo "Saved. Charges appear in the report within a minute."
