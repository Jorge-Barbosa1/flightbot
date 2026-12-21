#!/usr/bin/env bash
# Deploy automático: corre de 2 em 2 minutos (flightbot-deploy.timer). Se houver
# commits novos na master, corre os testes numa cópia à parte e, só se passarem, faz
# pull; se mudou o bot ou as dependências, instala e reinicia o serviço. Avisa no
# Discord quando atualiza e quando não consegue (testes, conflito, bot não arranca).
# Um commit que falhou não é tentado outra vez (avisa uma vez só): faz-se outro push,
# ou apaga-se data/.deploy_failed para repetir.
# O resto (flightwatch.py, config.yaml) não precisa de reinício: é lido a cada pedido.
set -uo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"
FAILED_MARK=data/.deploy_failed     # commit que falhou (para não avisar 720 vezes por dia)
TEST_DIR=$(mktemp -d)
trap 'rm -rf "$TEST_DIR"' EXIT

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
[ "$(cat "$FAILED_MARK" 2>/dev/null)" = "$new" ] && exit 0    # já falhou e já avisei: espera por outro push

# uma pesquisa a correr (pedido ou agendada)? espera pela próxima volta, para não a matar a meio
if pgrep -u "$(id -u)" -f "src/flightwatch.py" >/dev/null; then
    echo "há uma pesquisa a correr, tento daqui a 2 minutos"
    exit 0
fi

fail() {    # fail "título" "detalhes": avisa uma vez por commit e não atualiza
    echo "$1: $2"
    echo "$new" > "$FAILED_MARK"
    notify "⚠️ **Deploy automático parado** (${new:0:7}): $1. O bot continua na versão anterior (${old:0:7}).
\`\`\`
$(printf %s "$2" | tail -c 1500)
\`\`\`"
    exit 1
}

# 1. testes do commit novo, numa cópia à parte (a pasta do bot não é tocada)
deps=""
if ! git diff --quiet "$old" "$new" -- requirements.txt; then    # dependências novas: instala já
    git show "$new:requirements.txt" > "$TEST_DIR.req"
    uv pip install --python .venv/bin/python -q -r "$TEST_DIR.req" || fail "o pip install falhou" ""
    rm -f "$TEST_DIR.req"
    deps=1
fi
git archive origin/master | tar -x -C "$TEST_DIR"
if ! out=$(cd "$TEST_DIR" && "$OLDPWD/.venv/bin/python" -m pytest -q -p no:cacheprovider 2>&1); then
    fail "os testes falharam" "$(tail -25 <<<"$out")"
fi

# 2. atualiza
if ! out=$(git merge --ff-only -q origin/master 2>&1); then
    fail "há alterações locais na VM que chocam com o push (resolver com git status em ~/flightbot)" "$out"
fi
rm -f "$FAILED_MARK"

changed=$(git diff --name-only "$old" HEAD)
summary=$(git log --format='• %s (%an)' "$old..HEAD" | head -10)
echo "atualizado ${old:0:7} -> ${new:0:7}"
echo "$changed"

restart="$deps"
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
