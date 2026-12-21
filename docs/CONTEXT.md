# Contexto e notas

Notas para retomar o trabalho sem perder o fio. Começaram a 19 out 2026; revistas a 21 dez 2026.

## Objetivo

Jorge e a namorada querem ir aos Países Baixos no **Koningsdag** (o Dia do Rei, **27 de abril**; em
2027 cai a uma **terça-feira**). O bot nasceu para isso: avisar no Discord quando os voos a partir do
**Porto (OPO)** ficam baratos. Hoje é um bot para o grupo todo: qualquer pessoa pesquisa voos
(`/flight`, `/explorar`) e vigia as suas viagens (`/vigiar`). O Koningsdag é a vigilância #2.

## Como está montado (dez 2026)

- **Bot na VM** (`src/bot.py`, serviço `systemd --user` na conta `jbarbosa`, em `~/flightbot`).
  Liga-se ao Discord pelo gateway, por isso a VM não precisa de porta aberta. Faz ele próprio os
  agendamentos (hora de Lisboa): verificação 13h30 e 19h30, resumo de cada pessoa 8h30, cópia de
  segurança de `data/` às 4h.
- **Cada pedido corre o `src/flightwatch.py` num processo à parte.** Por isso uma alteração às
  pesquisas ou às mensagens entra no pedido seguinte, sem reiniciar o bot.
- **Mensagens em cartões (embeds) do Discord**: uma viagem por cartão, com ida e volta lado a lado.
  As menções (`<@id>`) vão sempre no texto da mensagem, porque dentro de um cartão não notificam.
- **Deploy automático**: um timer (`flightbot-deploy.timer`) corre o `deploy/autodeploy.sh` de 2 em
  2 minutos. Se houver commits novos na `master`, corre os testes numa cópia à parte e, só se
  passarem, faz pull (e reinicia o bot se mudou `bot.py`, `commands.py`, `requirements.txt` ou os
  ficheiros do systemd). Avisa no canal quando atualiza e quando falha (uma vez por commit). O
  GitHub não chega à VM (rede privada), por isso é a VM que vai buscar.
- **Testes também no GitHub Actions** (`.github/workflows/tests.yml`) em cada push e PR.
- **Código em módulos** (`src/`): `flightwatch.py` (pedidos, vigilâncias, main), `voos.py`
  (Google Flights e combinações), `mensagens.py` (cartões e envio), `datas.py`, `lugares.py` e
  `alojamento.py` (Airbnb).
- **Dados gravados de forma atómica** (ficheiro ao lado + troca): um reinício a meio não os estraga.
  O deploy espera que não haja pesquisas a correr antes de reiniciar.
- **Sinal de vida**: com `HEALTHCHECK_URL`, o bot faz ping ao healthchecks.io de 30 em 30 minutos;
  se parar (bot ou VM em baixo), chega um email.
- **Dados só na VM** (`data/watches.json`, `data/state.json`, no `.gitignore`). Cópia diária para o
  Discord como `.zip` (`--backup`), para o canal de `DISCORD_BACKUP_WEBHOOK_URL` se existir. Não vai
  para o repo porque o repo é **público** e as vigilâncias têm IDs do Discord e datas de viagem.

## História (o que já se tentou)

1. **out 2026**: script + webhook, corrido pelo GitHub Actions; o estado era commitado no repo
   (os commits "data: atualizar preços"). O cron do GitHub atrasava 3 a 6 horas.
2. **out 2026**: comandos do Discord por um Cloudflare Worker, que disparava o Actions; agendamentos
   passaram para o Cloudflare Cron.
3. **dez 2026**: tudo numa VM (bot + agendamentos), sem Worker nem Actions. Cada pessoa com as suas
   vigilâncias.

## Decisões

- **Sem IA e sem APIs pagas**: um script chega. Tudo grátis.
- **Preços**: `fast-flights` (scraping do Google Flights, sem chave), com duas correções nossas
  (página de consentimento da UE e lista de "melhores voos"). Isolado em `voos.fetch_cheapest()`.
  Confirmado: funciona, e da VM o Google não bloqueia.
- **Preço por pessoa, pesquisado já para o nº de pessoas** (por defeito 2): se só houver 1 lugar
  àquele preço, vê-se.
- **Ida e volta pesquisadas em separado** (e também como ida e volta na mesma companhia): permite
  misturar companhias e aeroportos, somando o comboio até ao destino final.
- **Anti-spam**: só alerta abaixo do limite e se for novo ou tiver baixado ≥ 5 €.

## Plano B para os preços (se o scraping falhar)

1. **SerpApi** (engine `google_flights`): grátis até ~100 pesquisas/mês, pouco para isto.
2. **Travelpayouts / Aviasales API**: grátis, preços em cache (menos exatos).
3. **Alertas nativos do Google Flights** (email, sem código), como segunda rede de segurança.

## Ideias para depois

- [x] Preços de alojamento: o Airbnb (o Booking bloqueia pedidos automáticos, fica só o link).
- [x] Datas flexíveis: `quando:entre 20/04 e 30/04 noites:3-5`.
- [ ] Ordenar também por voos + alojamento (hoje ordena só pelos voos).
- [ ] Resumos e alertas pessoais por mensagem privada ou numa thread por pessoa.

## Checklist da viagem (para além dos voos)

- [ ] **Alojamento**: Amesterdão dispara e esgota para o Koningsdag. Ver cedo, incluindo cidades
      à volta (Haarlem, Utrecht, Roterdão, Haia) com comboio.
- [ ] Documentos: cartão de cidadão/passaporte válidos (Países Baixos estão no espaço Schengen).
- [ ] Bagagem: nas low-cost o preço base quase só inclui um item pequeno. Comparar preços com a mesma
      bagagem (opção `bagagem:com mala de cabine`).
- [ ] Transporte local: comboio (NS) a partir dos aeroportos; no dia do Koningsdag há muita gente e
      os transportes enchem.
- [ ] Orçamento: voos, alojamento, comida, transportes. Em Amesterdão no Koningsdag tudo está mais caro.
- [ ] Seguro de viagem e cartão europeu de seguro de doença.
- [ ] Vestir de laranja.

## Segurança

- O repo é **público**. Os segredos (token do bot, URLs dos webhooks) ficam **só** no `.env` da VM
  (`chmod 600`). Nunca em código, nem em `config.yaml`, nem em commits. Quem tiver o URL de um webhook
  pode escrever no canal; quem tiver o token controla o bot. Se algum vazar: *Reset Token* no
  Developer Portal / apagar e recriar o webhook.
- Os dados das pessoas (`data/`) não vão para o repo (ver acima).
- Este projeto é pessoal: fica na conta pessoal do Jorge, **não** na organização FitnessUP.
