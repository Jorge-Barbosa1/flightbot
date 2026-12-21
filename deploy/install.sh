#!/usr/bin/env bash
# Instala/atualiza o FlightBot na VM (sem sudo). Correr dentro de ~/flightbot:
#   ./deploy/install.sh          # depois de um git pull, também serve para atualizar
set -euo pipefail
cd "$(dirname "$0")/.."

command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
[ -d .venv ] || uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -q -r requirements.txt

[ -f .env ] || { echo "Falta o .env (DISCORD_BOT_TOKEN, DISCORD_WEBHOOK_URL, ALLOWED_USERS)"; exit 1; }
chmod 600 .env

mkdir -p ~/.config/systemd/user
for unit in flightbot.service flightbot-deploy.service flightbot-deploy.timer; do
    ln -sf "$PWD/deploy/$unit" ~/.config/systemd/user/$unit
done
systemctl --user daemon-reload
systemctl --user enable flightbot >/dev/null
systemctl --user enable --now flightbot-deploy.timer >/dev/null   # deploy automático (git push -> VM)
systemctl --user restart flightbot
sleep 5
systemctl --user --no-pager status flightbot | head -5
