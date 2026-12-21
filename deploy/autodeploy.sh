#!/usr/bin/env bash
# Deploy automático: corre de 2 em 2 minutos (flightbot-deploy.timer). Se houver
# commits novos na master, faz pull; se mudou o bot ou as dependências, instala e
# reinicia o serviço. Avisa no Discord quando atualiza e quando não consegue.
# O resto (flightwatch.py, config.yaml) não precisa de reinício: é lido a cada pedido.
set -uo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"
FAILED_MARK=data/.deploy_failed     # commit que falhou (para não avisar 720 vezes por dia)

notify() {
    local url
    url=$(grep -E '^DISCORD_WEBHOOK_URL=' .env 2>/dev/null | cut -d= -f2- | tr -d "\"'")
    [ -n "$url" ] || return 0
    python3 -c 'import json,sys; print(json.dumps({"content": sys.argv[1][:1990]}))' "$1" |
        curl -fsS -m 15 -H "Content-Type: application/json" -d @- "$url" >/dev/null || true
}

git fetch -q origin master || { echo "git fetch falhou (rede?), tento daqui a bocado"; exit 0; }
old=$(git rev-parse HEAD)
new=$(git rev-parse origin/master)
[ "$old" = "$new" ] && exit 0

if ! out=$(git merge --ff-only -q origin/master 2>&1); then
    echo "pull falhou: $out"
    if [ "$(cat "$FAILED_MARK" 2>/dev/null)" != "$new" ]; then
        echo "$new" > "$FAILED_MARK"
        notify "⚠️ **Deploy automático falhou** (${new:0:7}). Há alterações locais na VM que chocam com o push:
\`\`\`
${out:0:1500}
\`\`\`
Resolver em \`~/flightbot\` (\`git status\`)."
    fi
    exit 1
fi
rm -f "$FAILED_MARK"

changed=$(git diff --name-only "$old" HEAD)
summary=$(git log --format='• %s (%an)' "$old..HEAD" | head -10)
echo "atualizado ${old:0:7} -> ${new:0:7}"
echo "$changed"

restart=""
if grep -qx 'requirements.txt' <<<"$changed"; then
    uv pip install --python .venv/bin/python -q -r requirements.txt && restart=1 || {
        notify "⚠️ **Deploy automático:** código atualizado (${new:0:7}) mas o \`pip install\` falhou. Ver \`journalctl --user -u flightbot-deploy\`."
        exit 1
    }
fi
grep -qE '^(src/bot\.py|src/commands\.py|deploy/.*\.(service|timer))$' <<<"$changed" && restart=1

if [ -n "$restart" ]; then
    systemctl --user daemon-reload
    systemctl --user restart flightbot
    sleep 5
    if ! systemctl --user is-active -q flightbot; then
        notify "❌ **Deploy automático:** o bot não arrancou depois de atualizar para ${new:0:7}. Ver \`journalctl --user -u flightbot\`."
        exit 1
    fi
    how="bot reiniciado"
else
    how="sem reinício, já está ativo"
fi
notify "🚀 **FlightBot atualizado** (${new:0:7}, $how)
$summary"
