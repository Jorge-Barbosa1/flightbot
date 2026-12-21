<div align="center">

# ✈️ FlightBot

**Um bot de Discord que encontra e vigia voos baratos a partir do Porto.**

Escreves `/flight destino:Roma quando:fins de semana de novembro` e dois minutos depois tens as
opções mais baratas no canal. Ou pedes-lhe para vigiar uma viagem e todas as manhãs recebes o top 5
dessa viagem, com aviso quando o preço baixar.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Discord](https://img.shields.io/badge/Discord-slash%20commands-5865F2?logo=discord&logoColor=white)
![Ubuntu](https://img.shields.io/badge/Ubuntu-VM-E95420?logo=ubuntu&logoColor=white)
![Custo](https://img.shields.io/badge/custo-0%20€-2ea44f)
[![Testes](https://github.com/Jorge-Barbosa1/flightbot/actions/workflows/tests.yml/badge.svg)](https://github.com/Jorge-Barbosa1/flightbot/actions/workflows/tests.yml)

</div>

---

## O que faz

| | |
|---|---|
| 🔎 **Pesquisa à medida** | `/flight` para qualquer cidade, aeroporto ou **país** inteiro |
| 🌍 **Para onde é mais barato?** | `/explorar` testa ~25 destinos e devolve o ranking |
| 📅 **Datas flexíveis** | "fins de semana de novembro", "próximos 4 fins de semana", "tarde 23/10", ou `quando:entre 20/04 e 30/04 noites:3-5` para descobrir o melhor dia para ir |
| 🎉 **Feriados e pontes** | "próximos feriados", "pontes de dezembro": conhece os feriados portugueses (e o São João) e monta os fins de semana prolongados |
| 👫 **Preço real para 2** | Pesquisa logo para o nº de pessoas: se só houver 1 lugar àquele preço, vê-se |
| 👀 **Vigilâncias** | Cada pessoa vigia as suas viagens: `/vigiar` (com ou sem preço máximo) ou um clique no botão **👀** de um resultado. Verifica 3× por dia e avisa-te no canal |
| 📊 **Resumo de cada um** | Às 8h30 cada pessoa recebe o top 5 de cada viagem que vigia; `/resumo` dá o mesmo na hora |
| 📉 **Histórico** | `/historico` desenha o gráfico da evolução do preço |
| 📈 **Compra já** | Avisa quando o preço sobe 3 vezes seguidas ou chega ao mínimo de sempre |
| 🧳 **Bagagem real** | Opção para somar a mala de cabine (nas low-cost muda tudo) |
| 🔀 **Mistura companhias** | Ida por uma companhia, volta por outra, até por aeroportos diferentes |
| 🚆 **Aeroportos vizinhos** | Soma o comboio até ao destino final (ex. voar para Weeze e apanhar o comboio para Amesterdão) |
| 🚉 **Partir de Lisboa** | Testa também Lisboa (ou Vigo/Santiago), com o comboio desde o Porto e o tempo para lá chegar |
| 🏨 **Alojamento** | Cada viagem traz o Airbnb mais barato e o mais barato bem avaliado para essas datas (e o total voos + casa por pessoa), mais links para o Booking e o Airbnb |
| 🚀 **Deploy automático** | Um push para a `master` chega ao bot em ~2 minutos, só se os testes passarem |
| 💾 **Cópia de segurança** | Todos os dias às 4h as vigilâncias e o histórico vão para o Discord num `.zip` |
| 💓 **Sinal de vida** | Com o healthchecks.io, recebes um email se o bot ou a VM forem abaixo |
| ⚠️ **Avisa se avariar** | Se o Google bloquear ou a página mudar, avisa no Discord (e outra vez quando voltar ao normal) |
| 🇳🇱 **Koningsdag 2027** | A viagem que deu origem a isto (agora a vigilância #2, com Lisboa e o comboio até Amesterdão) |

Tudo grátis: sem APIs pagas e sem IA, a correr numa VM.

## Comandos

```text
/flight   destino:Madrid ida:tarde 23/10 volta:cedo 25/10
/flight   destino:Itália quando:fins de semana de novembro bagagem:com mala de cabine
/flight   destino:Holanda ida:24/04 volta:01/05 origem:OPO,LIS
/flight   destino:Roma quando:entre 20/04 e 30/04 noites:3-5
/flight   destino:Londres quando:maio noites:4
/explorar quando:fins de semana de novembro max:100
/explorar quando:pontes de dezembro
/vigiar   destino:Holanda max:140 ida:tarde 23/04 volta:01/05
/vigiar   destino:Las Vegas ida:10/06 volta:20/06 sair_depois:8
/resumo
/historico
/vigilancias
/parar    id:2
```

<details>
<summary><b>Todas as opções</b></summary>

| Opção | Exemplos | O que faz |
|---|---|---|
| `destino` | `Madrid`, `Londres`, `Holanda`, `Espanha`, `MAD`, `MAD,BCN` | Cidade, país (todos os aeroportos principais) ou códigos |
| `ida` / `volta` | `23/10`, `23/10/2026`, `23/10 a 24/10`, `tarde 23/10`, `cedo 25/10` | Sem ano usa a próxima vez que o dia acontece. **tarde** = sair a partir das 17h; **cedo** = chegar ao Porto até às 15h |
| `quando` | `fins de semana de novembro`, `próximos 4 fins de semana`, `este fim de semana` | Em vez de ida/volta: testa cada fim de semana (sexta 17h → domingo) |
| `quando` *(flexível)* + `noites` | `entre 20/04 e 30/04` + `3-5`, `maio` + `4` | Testa todas as idas e voltas dentro da janela (máx. 45 dias) com essas noites (por defeito 2 a 7) e mostra o melhor dia de partida |
| `quando` *(feriados)* | `próximos feriados`, `próximos 6 feriados`, `pontes de dezembro` | Fins de semana prolongados: feriado à segunda/sexta, ou com ponte se calhar à terça/quinta |
| `pessoas` | `2`, `4` | Para quantas pessoas pesquisar (por defeito 2); o preço continua por pessoa |
| `sair_depois` / `chegar_ate` | `18`, `14` | Horas exatas para a ida e a volta |
| `bagagem` | `com mala de cabine` | Soma a mala de cabine ao preço |
| `top` | `5` | Quantas opções mostrar (por defeito 3) |
| `origem` | `LIS`, `OPO,LIS`, `todas` | Partida (por defeito `OPO`). Com várias, as outras somam o transporte desde o Porto |
| `max` *(`/vigiar`, `/explorar`)* | `120` | Preço máximo por pessoa, ida e volta. No `/vigiar` é opcional: sem ele a viagem só aparece no resumo |
| `id` *(`/historico`, `/parar`)* | `2` | Número da vigilância (no `/historico`, vazio = a tua primeira) |

</details>

### Como é uma resposta

Uma viagem por cartão, com a ida e a volta lado a lado:

```text
🔎 Pedido: OPO ⇄ Holanda (AMS, EIN, RTM), 23 abr → 1 mai, top 3 (por pessoa)
┃ ✈️ 1. 222 €/pessoa · sex 23 abr → sáb 1 mai
┃ 8 noites · ≈ 444 € para 2
┃ 🛫 Ida · sex 23 abr          🛬 Volta · sáb 1 mai
┃ OPO → AMS · 97 €             DUS → OPO · 125 €
┃ Air Europa · 1 escala        Eurowings · direto
┃ 🕒 20:10                     🕒 15:40 → 17:25
┃ Google Flights               🚆 +35 € comboio/autocarro
┃                              Google Flights
┃ 🏨 Alojamento em Amsterdam
┃ Booking · Airbnb
┃ 🚆 Düsseldorf (DUS): ~2h30, ICE direto do aeroporto
[👀 1. sex 23 abr → sáb 1 mai]   ← botão: pede o preço máximo e cria a vigilância
```

A barra do cartão é verde na melhor opção e quando está abaixo do teu limite, laranja quando o preço
está a subir.

## Como funciona

```mermaid
flowchart LR
    U["💬 /flight, /vigiar, /resumo"] -->|gateway| B["🤖 src/bot.py<br/>na VM (systemd)"]
    T["⏰ 8h30 resumo<br/>13h30 e 19h30 verificação"] --> B
    B -->|um processo por pedido| P["⚙️ src/flightwatch.py"]
    P -->|scraping| F["🔎 Google Flights"]
    G["🐙 push na master"] -.->|"VM puxa de 2 em 2 min<br/>(se os testes passarem)"| B
    P -->|resposta / alertas / resumos| D["📣 Discord"]
    P --> R[("🗂️ data/<br/>vigilâncias, estado")]
```

- **Google Flights** é a fonte: inclui Ryanair, Transavia, Vueling, TAP, KLM, Air Europa, Eurowings, etc. Os preços
  são lidos com [`fast-flights`](https://github.com/AWeirdDev/flights), com duas correções nossas:
  passar a página de consentimento da UE e ler também a lista de "melhores voos".
- **Ida e volta são pesquisadas em separado** (e também como bilhete de ida e volta), e o bot fica
  com a combinação mais barata.
- **O bot liga-se ao Discord pelo gateway** (como um cliente normal), por isso a VM não precisa de
  porta aberta nem de IP público. Os agendamentos são feitos pelo próprio bot, à hora de Lisboa.
- **Cada pessoa tem as suas viagens** em `data/watches.json`. O estado (último preço, histórico
  para o gráfico) fica em `data/state.json`. Os dois só existem na VM (estão no `.gitignore`); todos
  os dias às 4h vai uma cópia para o Discord.
- **Deploy automático:** a VM vê de 2 em 2 minutos se há commits novos na `master`
  (`deploy/autodeploy.sh`). Corre os testes numa cópia à parte e só atualiza se passarem; reinicia o
  bot só quando é preciso. Avisa no canal quando atualiza e quando não consegue.

## Instalação

<details>
<summary><b>1. Correr localmente</b></summary>

```bash
uv venv --python 3.12 .venv         # precisa de Python 3.10+ (o fast-flights não corre no 3.9)
source .venv/bin/activate            # Windows: .venv\Scripts\activate
uv pip install -r requirements.txt
cp .env.example .env                 # cola o URL do webhook do Discord
python src/flightwatch.py --test-discord
python src/flightwatch.py --dry-run  # pesquisa as vigilâncias e imprime, sem enviar nada
python src/flightwatch.py --dry-run --destino Roma --quando "fins de semana de novembro"
```
</details>

<details>
<summary><b>2. Na VM (bot + agendamentos)</b></summary>

1. **App do Discord**: <https://discord.com/developers/applications>. Em *Bot → Reset Token* copia o
   token. Em *General Information* o **Interactions Endpoint URL** tem de estar **vazio** (senão o
   Discord manda os comandos para lá em vez de para o bot).
2. Na VM (ligada pela VPN `ctvc`, `ssh flightbot-vm`):
   ```bash
   git clone git@github.com:Jorge-Barbosa1/flightbot.git ~/flightbot && cd ~/flightbot
   cp .env.example .env && nano .env    # DISCORD_BOT_TOKEN, DISCORD_WEBHOOK_URL, ALLOWED_USERS
   ./deploy/install.sh                  # uv + dependências + bot + deploy automático (sem sudo)
   ```
3. Para atualizar: basta fazer push para a `master` (a VM puxa sozinha). Logs:
   `journalctl --user -u flightbot -f` (bot) e `journalctl --user -u flightbot-deploy` (deploy).
   Se um deploy falhar, o aviso diz porquê; depois de resolver, um novo push (ou apagar
   `data/.deploy_failed`) faz tentar outra vez.
4. **Sinal de vida (opcional)**: criar uma conta grátis em <https://healthchecks.io>, um check com
   *Period* 30 min e *Grace* 30 min, e pôr o URL de ping em `HEALTHCHECK_URL` no `.env`
   (depois `systemctl --user restart flightbot`). Se o bot ou a VM forem abaixo, chega um email.
5. **Recuperar os dados** (se a VM morrer): descarregar o último `flightbot-data-AAAA-MM-DD.zip` do
   Discord e descompactar para `~/flightbot/data/`.
6. Adicionar o bot a um servidor:
   `https://discord.com/oauth2/authorize?client_id=<APP_ID>&scope=bot+applications.commands`
</details>

## Configuração

As definições gerais estão em [`config.yaml`](config.yaml): origem (Porto), outros aeroportos de
partida e o transporte até lá, escalas, bagagem, anti-spam, quantas viagens entram no resumo e os
destinos do `/explorar`. As viagens vigiadas são de cada pessoa e criam-se no Discord.

| Alerta | Quando |
|---|---|
| 🔔 Vigilância | Melhor preço ≤ `max` da vigilância, com menção a quem a criou; repete só se baixar mais 5 € |
| 📊 Resumo diário | Às 8h30, uma mensagem por pessoa com o top 5 de cada viagem dela |
| 📈 A subir | 3 subidas seguidas e pelo menos +10 € (ou +5%), uma vez por subida |
| 📉 Mínimo de sempre | ≥ 5 € abaixo do mínimo visto, depois de pelo menos 6 medições |
| ⚠️ Avaria | 2 execuções seguidas sem voos, ou uma pesquisa que rebentou |

## Estrutura

```text
src/bot.py                   bot do Discord: comandos, botões e agendamentos
src/commands.py              lista dos comandos (registados pelo bot ao arrancar)
src/flightwatch.py           pedidos, vigilâncias, alertas, resumos e cópia de segurança (o ponto de entrada)
src/voos.py                  pesquisa no Google Flights e combinações de ida e volta
src/mensagens.py             cartões do Discord, envio e gráfico do /historico
src/datas.py                 datas, fins de semana, feriados e pontes
src/lugares.py               cidades/países -> aeroportos
src/alojamento.py            preços do Airbnb para cada viagem
config.yaml                  definições gerais
deploy/                      serviços systemd, instalação e deploy automático na VM
.github/workflows/tests.yml  testes em cada push e pull request
data/                        vigilâncias e estado (só na VM, gerados pelo bot)
tests/                       testes sem rede (pytest)
docs/CONTEXT.md              notas e decisões do projeto
```

## Testes

```bash
pytest -q
```

## Limites

- **É scraping:** se o Google mudar a página, o `fast-flights` pode deixar de funcionar. A pesquisa
  está isolada em `voos.fetch_cheapest()` para ser fácil trocar de fonte. O mesmo vale para o
  Airbnb (`alojamento.py`): se falhar, os cartões saem só com os links.
- **Escalas:** por defeito só voos diretos ou com 1 escala (`max_stops` no config). Para longo curso
  (ex. Las Vegas) pode não haver nada com 1 escala; põe `max_stops: 2` ou `null`.
- **Malas de porão:** o Google Flights não soma o preço das malas de porão, só o da mala de cabine.
- **Preços indicativos:** confirma sempre no site da companhia antes de comprar.
