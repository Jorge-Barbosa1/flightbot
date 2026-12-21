#!/usr/bin/env python3
"""Bot do Discord do FlightBot (corre na VM como serviço systemd).

Liga-se ao Discord pelo gateway (a VM não precisa de porta aberta), recebe os
comandos (/flight, /vigiar, /resumo...) e os cliques no botão "👀 Vigiar", e
corre o flightwatch.py num processo à parte para cada pedido. A resposta com os
voos é enviada pelo próprio flightwatch.py (follow-up da interação).

Também faz os agendamentos (hora de Lisboa): verificação das vigilâncias às
13h30 e 19h30, o resumo diário de cada pessoa às 8h30 e a cópia de segurança
de data/ às 4h.

Variáveis (.env na raiz do repo):
  DISCORD_BOT_TOKEN    token do bot (Developer Portal -> Bot -> Reset Token)
  DISCORD_WEBHOOK_URL  canal dos alertas e dos resumos diários
  DISCORD_BACKUP_WEBHOOK_URL (opcional) canal da cópia de segurança diária (senão vai para o de cima)
  ALLOWED_USERS        (opcional) IDs do Discord autorizados, separados por vírgulas
  HEALTHCHECK_URL      (opcional) URL de ping do healthchecks.io: o bot faz ping de 30 em 30
                       minutos e, se deixar de fazer (bot ou VM em baixo), o healthchecks avisa por email
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
from collections import deque
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord.ext import tasks

sys.path.insert(0, str(Path(__file__).resolve().parent))
from commands import COMMANDS  # noqa: E402
from flightwatch import ROOT, load_dotenv  # noqa: E402

API = "https://discord.com/api/v10"
LISBON = ZoneInfo("Europe/Lisbon")
SUMMARY_AT = time(8, 30, tzinfo=LISBON)
CHECKS_AT = [time(13, 30, tzinfo=LISBON), time(19, 30, tzinfo=LISBON)]
BACKUP_AT = time(4, 0, tzinfo=LISBON)
HEARTBEAT_MINUTES = 30
NAMES = {c["name"] for c in COMMANDS}
WRITERS = {"vigiar", "parar"}     # mexem em data/: vão um de cada vez, como as agendadas


# o que aparece logo no Discord enquanto a pesquisa corre
def pending_text(p: dict) -> str:
    when = p.get("quando") or f"ida {p.get('ida') or '?'}, volta {p.get('volta') or '?'}"
    match p["acao"]:
        case "vigiar":
            limit = f", até {p['max']} €" if p.get("max") else ""
            return f"👀 A criar a vigilância para **{p['destino']}** ({when}{limit})… resposta em 1-3 minutos."
        case "resumo":
            return "📊 A pesquisar as tuas viagens… a resposta chega aqui em 1-4 minutos."
        case "vigilancias":
            return "📋 A ir buscar a lista de vigilâncias…"
        case "parar":
            return f"🛑 A parar a vigilância #{p['id']}…"
        case "explorar":
            return f"🌍 A ver para onde é mais barato ({when})… são muitos destinos, a resposta chega em 2-4 minutos."
        case "historico":
            return f"📉 A desenhar o histórico da vigilância #{p['id']}…" if p.get("id") else \
                "📉 A desenhar o histórico…"
        case _:
            return f"🔎 A procurar voos para **{p['destino']}** ({when})… a resposta chega aqui em 1-3 minutos."


# botão "👀 Vigiar": custom_id = v|destino|ida|volta|hora_min|chegar_ate|mala|origem
def parse_watch_id(cid: str) -> dict:
    _, destino, ida, volta, sair, chegar, mala, origem = cid.split("|")
    return {"destino": destino, "ida": ida, "volta": volta,
            "sair_depois": int(sair) if sair else None,
            "chegar_ate": int(chegar) if chegar else None,
            "bagagem": "cabine" if mala == "1" else None,
            "origem": origem or None}


def find_input(components: list, cid: str):
    for c in components or []:
        if c.get("custom_id") == cid and "value" in c:
            return c["value"]
        inner = find_input(c.get("components") or ([c["component"]] if "component" in c else []), cid)
        if inner is not None:
            return inner
    return None


async def run_flightwatch(*args: str) -> tuple[int, str]:
    """Corre o flightwatch.py; o output vai para o journal. Devolve (código, últimas linhas)."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(ROOT / "src" / "flightwatch.py"), *args, cwd=ROOT,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    tail: deque[str] = deque(maxlen=15)
    async for raw in proc.stdout:
        line = raw.decode(errors="replace").rstrip()
        print(line, flush=True)
        tail.append(line)
    return await proc.wait(), "\n".join(tail)


class FlightBot(discord.Client):
    def __init__(self) -> None:
        super().__init__(intents=discord.Intents.none())
        self.lock = asyncio.Lock()
        self.allowed = {u.strip() for u in os.environ.get("ALLOWED_USERS", "").split(",") if u.strip()}
        self.web: aiohttp.ClientSession | None = None

    async def setup_hook(self) -> None:
        self.web = aiohttp.ClientSession()
        app = await self.application_info()
        await self.http.bulk_upsert_global_commands(app.id, COMMANDS)
        print("comandos registados:", ", ".join(f"/{c['name']}" for c in COMMANDS), flush=True)
        self.daily_summary.start()
        self.checks.start()
        self.backup.start()
        if os.environ.get("HEALTHCHECK_URL"):
            self.heartbeat.start()

    async def close(self) -> None:
        if self.web:
            await self.web.close()
        await super().close()

    # ------------------------------------------------------------ respostas (como o worker)
    async def callback(self, it: discord.Interaction, body: dict) -> None:
        async with self.web.post(f"{API}/interactions/{it.id}/{it.token}/callback", json=body) as r:
            if r.status >= 400:
                print("callback recusado:", r.status, await r.text(), flush=True)

    async def reply(self, it: discord.Interaction, content: str) -> None:
        await self.callback(it, {"type": 4, "data": {"content": content, "flags": 64}})  # só quem pediu vê

    async def edit_original(self, p: dict, content: str) -> None:
        url = f"{API}/webhooks/{p['app_id']}/{p['token']}/messages/@original"
        async with self.web.patch(url, json={"content": content}):
            pass

    async def notify(self, text: str) -> None:
        url = os.environ.get("DISCORD_WEBHOOK_URL")
        if url:
            async with self.web.post(url, json={"content": text[:1990]}):
                pass

    # ------------------------------------------------------------ interações
    async def on_interaction(self, it: discord.Interaction) -> None:
        data = it.data or {}
        if self.allowed and str(it.user.id) not in self.allowed:
            return await self.reply(it, "Não tens autorização para usar este bot.")
        base = {"user": str(it.user.id), "app_id": str(it.application_id), "token": it.token}
        cid = data.get("custom_id", "")

        # clique no botão "👀 Vigiar": pede o preço máximo numa janela
        if it.type == discord.InteractionType.component and cid.startswith("v|"):
            w = parse_watch_id(cid)
            return await self.callback(it, {"type": 9, "data": {
                "custom_id": f"m{cid}",
                "title": f"Vigiar {w['destino']}"[:45],
                "components": [{"type": 1, "components": [{
                    "type": 4, "custom_id": "max", "style": 1,
                    "label": "Avisar abaixo de (€ por pessoa, ida e volta)",
                    "placeholder": "ex. 150 (vazio = só no resumo diário)",
                    "min_length": 0, "max_length": 5, "required": False,
                }]}],
            }})

        # janela submetida: cria a vigilância
        if it.type == discord.InteractionType.modal_submit and cid.startswith("mv|"):
            text = str(find_input(data.get("components"), "max") or "").strip()
            digits = "".join(ch for ch in text if ch.isdigit())
            if text and not digits:
                return await self.reply(it, "Escreve só o número, por exemplo 150 (ou deixa vazio).")
            pedido = {"acao": "vigiar", **parse_watch_id(cid[1:]), "max": int(digits) if digits else None, **base}
        elif it.type == discord.InteractionType.application_command and data.get("name") in NAMES:
            options = {o["name"]: o["value"] for o in data.get("options") or []}
            pedido = {"acao": data["name"], **options, **base}
        else:
            return await self.reply(it, "Comando desconhecido.")

        await self.callback(it, {"type": 5})     # "a pensar..." até a resposta chegar
        await self.edit_original(pedido, pending_text(pedido))
        lock = self.lock if pedido["acao"] in WRITERS else contextlib.nullcontext()
        async with lock:
            code, tail = await run_flightwatch("--pedido-json", json.dumps(pedido))
        if code:
            await self.edit_original(pedido, "❌ Algo correu mal com este pedido. Já avisei no canal.")
            await self.notify(f"⚠️ **O /{pedido['acao']} rebentou** (código {code}):\n```\n{tail[-1500:]}\n```")

    # ------------------------------------------------------------ agendamentos
    async def scheduled(self, *args: str) -> None:
        async with self.lock:
            code, tail = await run_flightwatch(*args)
        if code:
            await self.notify(f"⚠️ **A pesquisa agendada rebentou** (código {code}):\n```\n{tail[-1500:]}\n```")

    @tasks.loop(time=SUMMARY_AT)
    async def daily_summary(self) -> None:
        await self.scheduled("--summary")

    @tasks.loop(time=CHECKS_AT)
    async def checks(self) -> None:
        await self.scheduled()

    @tasks.loop(time=BACKUP_AT)
    async def backup(self) -> None:
        await self.scheduled("--backup")

    @tasks.loop(minutes=HEARTBEAT_MINUTES)
    async def heartbeat(self) -> None:
        """'Estou vivo' para o healthchecks.io. Só sai se o bot estiver ligado ao Discord."""
        if not self.is_ready():
            return
        try:
            async with self.web.get(os.environ["HEALTHCHECK_URL"], timeout=aiohttp.ClientTimeout(total=15)):
                pass
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            print("ping do healthcheck falhou:", e, flush=True)

    @heartbeat.before_loop
    async def _heartbeat_after_login(self) -> None:
        await self.wait_until_ready()      # o primeiro ping só depois de ligado


def main() -> None:
    load_dotenv()
    token = os.environ.get("DISCORD_BOT_TOKEN")
    if not token:
        sys.exit("Falta DISCORD_BOT_TOKEN no .env")
    FlightBot().run(token)


if __name__ == "__main__":
    main()
