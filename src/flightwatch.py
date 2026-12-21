#!/usr/bin/env python3
"""FlightBot: vigia preços de voos e avisa no Discord.

Cada pessoa vigia as suas viagens (/vigiar no Discord, guardadas em
data/watches.json). Nas corridas agendadas cada vigilância é pesquisada, avisa
no canal quando fica abaixo do limite, e uma vez por dia cada pessoa recebe o
seu resumo com o top N de cada viagem (também a pedido, com /resumo).

Pesquisa a ida e a volta em separado (só ida), o que permite misturar
companhias e aeroportos: ex. ir pela Ryanair para Weeze e voltar de Amesterdão.
Nos aeroportos de `roundtrip` de cada vigilância pesquisa também ida e volta na
mesma companhia, e fica com a opção mais barata.

Uso:
    python src/flightwatch.py                # pesquisa as vigilâncias e envia alertas
    python src/flightwatch.py --dry-run      # não envia nada ao Discord, só imprime
    python src/flightwatch.py --summary      # + resumo diário de cada pessoa
    python src/flightwatch.py --test-discord # envia uma mensagem de teste ao webhook
    python src/flightwatch.py --backup       # cópia de segurança de data/ para o Discord

Pedido à medida (manda os N melhores para essas datas, sem mexer nos alertas):
    python src/flightwatch.py --ida 23/04 --volta 01/05 --top 3 --hora 17
    python src/flightwatch.py --ida "23/04 a 24/04" --volta "30/04 a 01/05"
    python src/flightwatch.py --destino Madrid --ida "tarde 23/10" --volta "cedo 25/10"
    python src/flightwatch.py --destino Roma --quando "fins de semana de novembro" --bagagem cabine
    python src/flightwatch.py --destino Roma --quando "entre 20/04 e 30/04" --noites 3-5   # flexível
    python src/flightwatch.py --pedido-json '{"acao": "flight", "destino": "MAD", ...}'  # vindo do Discord

Outros comandos do Discord: /explorar (para onde é mais barato?) e /historico
(gráfico da evolução do preço). Os comandos chegam pelo bot (src/bot.py).
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alojamento  # noqa: E402
from datas import (EARLY_HOUR, EARLY_WORDS, LATE_HOUR, LATE_WORDS, MAX_FLEX_DAYS, daterange,  # noqa: E402
                   fmt_day, is_holiday_text, month_window, parse_holidays, parse_nights, parse_span,
                   parse_when, parse_window, split_words)
from lugares import is_country, resolve_airports  # noqa: E402
from mensagens import (BLUE, GREEN, ORANGE, button_rows, money, price_chart, send_discord,  # noqa: E402
                       send_discord_file, series_summary, stay_query, trip_embed, watch_button)
from voos import (Leg, Trip, best_per_departure, build_searches, build_trips, date_pairs,  # noqa: E402
                  fetch_cheapest, ground_cost, search_all, search_origins)

MAX_FLEX_SEARCHES = 200   # datas flexíveis: acima disto demora demais (o Discord espera 15 min)


ROOT = Path(__file__).resolve().parent.parent


CONFIG_PATH = ROOT / "config.yaml"


STATE_PATH = ROOT / "data" / "state.json"


WATCHES_PATH = ROOT / "data" / "watches.json"


MAX_WATCHES = 10     # por pessoa


def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def parse_bags(bagagem: str | None) -> int:
    """Malas de cabine a incluir no preço (o Google só sabe somar a de cabine)."""
    if not bagagem or str(bagagem).lower() in ("nenhuma", "não", "nao", "no", "false", "0"):
        return 0
    if str(bagagem).lower() in ("cabine", "sim", "yes", "true", "1", "carry-on"):
        return 1
    raise ValueError("bagagem: usa 'cabine' (mala de cabine incluída) ou deixa vazio.")


def apply_request(cfg: dict, ida: str | None, volta: str | None, top: int | None, hora: int | None,
                  destino: str | None = None, chegar_ate: int | None = None,
                  origem: str | None = None, today: date | None = None,
                  quando: str | None = None, bagagem: str | None = None,
                  pessoas: int | None = None, noites: str | None = None) -> dict:
    """Config para um pedido à medida: só essas datas, top N, e opcionalmente
    outro destino/origem, hora mínima de partida na ida e hora máxima de
    chegada a casa na volta. 'tarde' na ida e 'cedo' na volta também valem.

    Com `quando` (ex. 'fins de semana de novembro') testa cada fim de semana,
    sexta a partir das 17h (ou `hora`) -> domingo, e mostra o melhor de cada.

    Datas flexíveis: `quando` 'entre 20/04 e 30/04' (ou um mês, ex. 'maio', com
    `noites`) testa todas as idas e voltas dentro da janela com 2 a 7 noites (ou as
    `noites` pedidas, ex. '3-5') e mostra o melhor dia de partida."""
    window = None
    if quando:
        window = parse_window(quando, today) or (month_window(quando, today) if noites else None)
    if window:
        if ida or volta:
            raise ValueError("Usa 'quando' ou 'ida'/'volta', não os dois.")
        a, b = window
        lo, hi = parse_nights(noites)
        span = (date.fromisoformat(b) - date.fromisoformat(a)).days
        if span > MAX_FLEX_DAYS:
            raise ValueError(f"A janela tem {span} dias; o máximo é {MAX_FLEX_DAYS}. Encurta as datas.")
        if span < lo:
            raise ValueError(f"Entre {fmt_day(a)} e {fmt_day(b)} não cabem {lo} noites.")
        last_out = (date.fromisoformat(b) - timedelta(days=lo)).isoformat()
        first_ret = (date.fromisoformat(a) + timedelta(days=lo)).isoformat()
        out_days, ret_days = daterange(a, last_out), daterange(first_ret, b)
        dates = {"outbound": [a, last_out], "return": [first_ret, b], "min_nights": lo, "max_nights": hi,
                 "flexible": True}
        top = top or 5
        per_pair = 1
    elif quando:
        if ida or volta:
            raise ValueError("Usa 'quando' ou 'ida'/'volta', não os dois.")
        labels = {}
        if is_holiday_text(quando):
            pairs, labels = parse_holidays(quando, today, cfg.get("local_holidays"))
        else:
            pairs = parse_when(quando, today)
        hora = LATE_HOUR if hora is None else hora     # a ida é sempre num dia de trabalho
        out_days, ret_days = [o for o, _ in pairs], [r for _, r in pairs]
        dates = {"pairs": [list(x) for x in pairs], "outbound": [out_days[0], out_days[-1]],
                 "return": [ret_days[0], ret_days[-1]], "min_nights": 0, "max_nights": 60,
                 "labels": labels}
        top = top or len(pairs)
        per_pair = 1
    else:
        if not (ida and volta):
            raise ValueError("Faltam as datas de ida e de volta (ou usa 'quando', "
                             "ex. 'fins de semana de novembro').")
        ida, ida_words = split_words(ida)
        volta, volta_words = split_words(volta)
        if hora is None and ida_words & LATE_WORDS:
            hora = LATE_HOUR
        if chegar_ate is None and volta_words & EARLY_WORDS:
            chegar_ate = EARLY_HOUR
        out, ret = parse_span(ida, today), parse_span(volta, today)
        if ret[-1] < out[0]:
            raise ValueError("A volta é antes da ida.")
        out_days, ret_days = daterange(*out), daterange(*ret)
        dates = {"outbound": out, "return": ret, "min_nights": 0, "max_nights": 60}
        top = top or 3
        per_pair = top
        if noites:          # ida e volta em intervalos + nº de noites: também é flexível
            dates["min_nights"], dates["max_nights"] = parse_nights(noites)
            dates["flexible"] = True
            per_pair = 1
    dates["earliest_departure"] = {d: hora for d in out_days} if hora is not None else {}
    dates["latest_arrival"] = {d: chegar_ate for d in ret_days} if chegar_ate is not None else {}

    new = {**cfg}
    new["search_origins"] = {}
    if origem:
        text = origem.strip().lower()
        if text in ("todas", "todos", "all", "tudo"):
            codes = [cfg["origin"], *(cfg.get("origins") or {})]
        else:
            codes = resolve_airports(re.sub(r"\s+(e|and|\+)\s+", ",", origem))
        new["origin"] = codes[0]
        new["search_origins"] = {c: None for c in codes[1:]}
    if destino:
        codes = resolve_airports(destino)
        new["airports"] = {c: {"name": c, "ground_cost": 0} for c in codes}
        new["roundtrip_airports"] = codes[:3]
        new["stay_city"] = None
    elif "airports" not in cfg:
        raise ValueError("Falta o destino.")
    if chegar_ate is not None:
        # nos bilhetes de ida e volta o Google só diz a hora da ida: não dá para filtrar a volta
        new["roundtrip_airports"] = []
    new["dates"] = dates
    new["alerts"] = {**cfg["alerts"], "summary_top_n": top}
    new["search"] = {**cfg["search"], "options_per_search": per_pair, "carry_on_bags": parse_bags(bagagem)}
    if pessoas:
        if not 1 <= pessoas <= 9:
            raise ValueError("pessoas: entre 1 e 9.")
        new["search"]["passengers"] = pessoas
    new["max_queries_per_run"] = None
    new["request"] = {"per_pair": per_pair, "destino": destino, "origem": origem}
    if dates.get("flexible"):
        if not date_pairs(new):
            raise ValueError("Não há nenhuma combinação de ida e volta com essas noites.")
        if len(date_pairs(new)) > 10:
            new["roundtrip_airports"] = []        # as idas e voltas soltas já cobrem tudo
        n = len(build_searches(new))
        if n > MAX_FLEX_SEARCHES:
            raise ValueError(f"Isso dá {n} pesquisas (o máximo é {MAX_FLEX_SEARCHES}). Encurta a janela "
                             "ou escolhe menos aeroportos/origens.")
        new["search"]["workers"] = cfg["search"].get("explore_workers", 6)
    return new


def write_json(path: Path, data) -> None:
    """Grava de forma atómica: escreve num ficheiro ao lado e troca. Se o processo
    morrer a meio (ex. o bot a reiniciar), fica o ficheiro antigo inteiro."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=isinstance(data, dict), ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def set_aside(path: Path) -> Path:
    """Põe de lado um ficheiro estragado (não o apaga) e devolve onde ficou."""
    bad = path.with_name(f"{path.name}.estragado-{datetime.now():%Y%m%d-%H%M%S}")
    path.rename(bad)
    return bad


def load_state(path: Path = STATE_PATH) -> dict:
    if path.exists():
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            # o estado é só histórico: guarda-se o estragado e começa-se de novo
            print(f"! {path.name} estragado, guardado em {set_aside(path).name}; começo com o estado vazio")
            return {}
        # descarta chaves do formato antigo (ida+volta por rota)
        return {k: v for k, v in state.items() if ">" in k or k.startswith(("_", "watch:"))}
    return {}


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    write_json(path, state)


def backup(dry_run: bool = False, watches_path: Path = WATCHES_PATH, state_path: Path = STATE_PATH,
           today: date | None = None) -> int:
    """Cópia de segurança diária: as vigilâncias e o estado (histórico de preços)
    num .zip enviado para o Discord, para não se perderem se a VM morrer.
    Vai para DISCORD_BACKUP_WEBHOOK_URL se existir (outro canal), senão para o canal normal."""
    files = [p for p in (watches_path, state_path) if p.exists()]
    if not files:
        print("nada para copiar")
        return 0
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, p.name)
    day = (today or date.today()).isoformat()
    n = len(load_watches(watches_path))
    text = (f"💾 Cópia de segurança de {fmt_day(day)} ({n} vigilância{'s' if n != 1 else ''} e histórico). "
            "Para recuperar: descompactar para `~/flightbot/data/` na VM.")
    send_discord_file(text, buf.getvalue(), f"flightbot-data-{day}.zip", dry_run, "application/zip",
                      os.environ.get("DISCORD_BACKUP_WEBHOOK_URL"))
    return 0


def find_stays(trips: list[Trip], cfg: dict) -> dict:
    """Preços do Airbnb para as viagens que vão ser mostradas (se `stays.airbnb`
    estiver ligado no config). Uma pesquisa por cidade e datas, em paralelo."""
    if not (cfg.get("stays") or {}).get("airbnb"):
        return {}
    queries = [q for q in (stay_query(t, cfg) for t in trips) if q]
    return alojamento.fetch_many(queries, fetch=alojamento.fetch_stays)


def run(cfg: dict, request: str, dry_run: bool = False, fetch=fetch_cheapest,
        sleep=time.sleep) -> int:
    """Pedido à medida (/flight) com o título `request`: manda o top N para o
    Discord (mesmo que não haja nada). Não mexe no estado."""
    legs, all_failed = search_all(cfg, fetch, sleep)
    if not legs and all_failed:
        send_discord("❌ Não consegui pesquisar agora (o Google pode estar a bloquear). "
                     "Tenta outra vez daqui a bocado.", dry_run)
        return 0

    trips = build_trips(legs, cfg, per_pair=cfg.get("request", {}).get("per_pair", 1))
    if cfg["dates"].get("flexible"):
        trips = best_per_departure(trips)
    top = trips[: cfg["alerts"]["summary_top_n"]]
    extra = " (voos + comboio, por pessoa)" if any(ground_cost(cfg, a) for a in cfg["airports"]) \
        else " (por pessoa)"
    body = f"🔎 **Pedido: {request}**{extra}\n"
    body += "👀 Carrega num botão para vigiar essas datas e seres avisado quando baixar." if top \
        else "Não encontrei voos para essas datas."
    stays = find_stays(top, cfg)
    embeds = [trip_embed(t, cfg, rank=i, color=GREEN if i == 1 else BLUE, stays=stays)
              for i, t in enumerate(top, 1)]
    rows = button_rows([watch_button(f"👀 {i}. {fmt_day(t.out.day)} → {fmt_day(t.ret_day)}", t, cfg)
                        for i, t in enumerate(top[:5], 1)])
    send_discord(body, dry_run, rows, embeds=embeds)
    return 0


HEALTH_BAD_RUNS = 2   # execuções seguidas sem voos até avisar


def health_check(state: dict, ok: bool, errors: list[str], dry_run: bool = False) -> None:
    """Avisa no Discord quando as vigilâncias deixam de devolver voos (o Google a
    bloquear ou a página a mudar) e quando volta a funcionar. Uma vez de cada."""
    h = state.setdefault("_health", {"bad_runs": 0, "alerted": False})
    if ok:
        if h.get("alerted"):
            send_discord("✅ **O FlightBot voltou a conseguir pesquisar voos.** Está tudo normal outra vez.",
                         dry_run)
        h.update(bad_runs=0, alerted=False)
        return
    h["bad_runs"] = h.get("bad_runs", 0) + 1
    if h["bad_runs"] >= HEALTH_BAD_RUNS and not h.get("alerted"):
        why = f"Último erro: `{errors[-1]}`" if errors else "As pesquisas vieram sem nenhum voo."
        send_discord(
            f"⚠️ **O FlightBot não está a conseguir pesquisar voos** ({h['bad_runs']} execuções seguidas).\n"
            f"{why}\nPode ser o Google a bloquear os pedidos ou a página ter mudado. Enquanto isto durar "
            "não chegam alertas. Detalhes na VM: `journalctl --user -u flightbot`. "
            "Aviso outra vez quando voltar ao normal.",
            dry_run)
        h["alerted"] = True


def trend_signal(tstate: dict, total: float, now: str, min_drop: float, label: str) -> str | None:
    """Guarda o melhor preço desta corrida e diz se é altura de agir:
    📈 3 subidas seguidas (pelo menos +10 € ou +5% no total), uma vez por subida;
    📉 novo mínimo desde que se começou a vigiar (com pelo menos 6 medições)."""
    series = tstate.setdefault("series", [])
    prev = [v for _, v in series]
    value = round(total)
    series.append([now, value])
    del series[:-300]
    vals = prev + [value]
    if len(vals) >= 2 and vals[-1] < vals[-2]:
        tstate["rise_alerted"] = False
    if (len(vals) >= 4 and vals[-4] < vals[-3] < vals[-2] < vals[-1]
            and vals[-1] - vals[-4] >= max(10, 0.05 * vals[-4]) and not tstate.get("rise_alerted")):
        tstate["rise_alerted"] = True
        return (f"📈 **{label}: o preço está a subir** – {' → '.join(map(str, vals[-4:]))} €/pessoa. "
                "Se gostas de alguma opção, pode ser altura de comprar.")
    if len(prev) >= 6 and value <= min(prev) - min_drop:
        return (f"📉 **{label}: o preço mais baixo desde que comecei a vigiar** – {value} €/pessoa "
                f"(o mínimo era {min(prev)} €).")
    return None


def load_watches(path: Path = WATCHES_PATH) -> list[dict]:
    """As vigilâncias de toda a gente. Se o ficheiro estiver estragado pára tudo
    (em vez de o tratar como vazio, o que fazia o próximo /vigiar apagar as outras)."""
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"{path} está estragado ({e}). Recuperar da última cópia de segurança "
                           "no Discord (flightbot-data-*.zip).") from e


def save_watches(watches: list[dict], path: Path = WATCHES_PATH) -> None:
    write_json(path, watches)


def active_watches(watches: list[dict], today: date | None = None) -> list[dict]:
    """As que ainda têm datas de ida no futuro."""
    today = (today or date.today()).isoformat()
    return [w for w in watches if max(o for o, _ in date_pairs({"dates": w["dates"]})) >= today]


def watch_cfg(cfg: dict, w: dict) -> dict:
    return {
        **cfg,
        "origin": w["origin"],
        "airports": (w["airports"] if isinstance(w["airports"], dict)
                     else {a: {"name": a, "ground_cost": 0} for a in w["airports"]}),
        "roundtrip_airports": w["roundtrip"],
        "search_origins": w.get("search_origins", {}),
        "stay_city": w.get("stay_city"),
        "dates": w["dates"],
        "search": {**cfg["search"], "carry_on_bags": w.get("carry_on_bags", 0), "options_per_search": 1,
                   "passengers": w.get("passengers", cfg["search"]["passengers"]),
                   # as flexíveis têm muitas pesquisas: em paralelo, como o /explorar
                   "workers": cfg["search"].get("explore_workers", 6) if w["dates"].get("flexible") else 1},
        "max_queries_per_run": None,
    }


def check_watch(cfg: dict, w: dict, wstate: dict, now: str, fetch=fetch_cheapest,
                sleep=time.sleep, errors: list | None = None) -> tuple[list[tuple[str, list[dict]]], list[Trip]]:
    """Pesquisa uma vigilância. Devolve as mensagens a enviar (texto, cartões) e
    as viagens (a mais barata de cada par de datas, ordenadas por preço)."""
    wc = watch_cfg(cfg, w)
    legs, _ = search_all(wc, fetch, sleep, errors)
    trips = build_trips(legs, wc)
    if not trips:
        return [], []
    best = trips[0]
    min_drop = cfg["alerts"]["min_drop_to_realert"]
    msgs = []
    under = [t for t in trips if w.get("max") and t.total <= w["max"]]
    last = wstate.get("last_alerted")
    if under and (last is None or best.total <= last - min_drop):
        who = f"<@{w['user']}> " if w.get("user") else ""
        stays = find_stays(under[:3], wc)
        msgs.append((f"🔔 {who}**Vigilância #{w['id']}** ({w['label']}): abaixo de {w['max']} €/pessoa!",
                     [trip_embed(t, wc, color=GREEN, stays=stays) for t in under[:3]]))
        wstate["last_alerted"] = best.total
    signal = trend_signal(wstate.setdefault("trend", {}), best.total, now, min_drop, f"Vigilância #{w['id']}")
    if signal:
        msgs.append((signal, [trip_embed(best, wc, color=ORANGE)]))
    wstate["last_seen"] = best.total
    wstate["best_seen"] = min(best.total, wstate.get("best_seen", best.total))
    wstate["updated"] = now
    return msgs, trips


def limit_text(w: dict) -> str:
    return f" · limite {w['max']} €" if w.get("max") else ""


def watch_block(cfg: dict, w: dict, trips: list[Trip]) -> tuple[str, list[dict]]:
    """Uma vigilância no resumo: título e o top N das viagens (a verde as que
    estão abaixo do limite)."""
    head = f"🧳 **#{w['id']} {w['label']}**{limit_text(w)}"
    if not trips:
        return f"{head}\nPara já não encontrei voos para essas datas.", []
    wc = watch_cfg(cfg, w)
    if w["dates"].get("flexible"):
        trips = best_per_departure(trips)
    top = trips[: cfg["alerts"]["summary_top_n"]]
    stays = find_stays(top, wc)
    return head, [trip_embed(t, wc, rank=i, color=GREEN if w.get("max") and t.total <= w["max"] else BLUE,
                             stays=stays)
                  for i, t in enumerate(top, 1)]


def send_summary(title: str, blocks: list[tuple[str, list[dict]]], dry_run: bool = False) -> None:
    """Resumo: uma mensagem por vigilância (título + cartões); o título geral
    (com a menção) vai só na primeira."""
    for i, (head, embeds) in enumerate(blocks):
        send_discord(f"{title}\n\n{head}" if i == 0 else head, dry_run, embeds=embeds)


def run_watches(cfg: dict, dry_run: bool = False, summary: bool = False, fetch=fetch_cheapest,
                state_path: Path = STATE_PATH, watches_path: Path = WATCHES_PATH,
                sleep=time.sleep, today: date | None = None) -> int:
    """Corrida agendada: verifica cada vigilância ativa (alertas no canal) e,
    no resumo diário, manda a cada pessoa o top N de cada uma das suas viagens."""
    watches = active_watches(load_watches(watches_path), today)
    if not watches:
        return 0
    state = load_state(state_path)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    errors: list[str] = []
    found = False
    blocks: dict[str | None, list[tuple[str, list[dict]]]] = {}
    for w in watches:
        print(f"Vigilância #{w['id']}: {w['label']}")
        wstate = state.setdefault(f"watch:{w['id']}", {})
        if wstate.get("last_alerted") is None and w.get("alerted_at_creation") is not None:
            wstate["last_alerted"] = w["alerted_at_creation"]   # já foi mostrado ao criar
        msgs, trips = check_watch(cfg, w, wstate, now, fetch, sleep, errors)
        found = found or bool(trips)
        for text, embeds in msgs:
            send_discord(text, dry_run, embeds=embeds)
        if summary:         # o bloco pesquisa o alojamento: só quando há resumo para mandar
            blocks.setdefault(w.get("user"), []).append(watch_block(cfg, w, trips))
    health_check(state, found, errors, dry_run)
    if summary:
        for user, parts in blocks.items():
            who = f" <@{user}>" if user else ""
            send_summary(f"📊 **Resumo diário**{who} – viagens mais baratas agora (por pessoa)", parts, dry_run)
    if not dry_run:
        save_state(state, state_path)
    return 0


def resumo(cfg: dict, user: str | None, dry_run: bool = False, fetch=fetch_cheapest,
           sleep=time.sleep, watches_path: Path = WATCHES_PATH, today: date | None = None) -> int:
    """/resumo: o resumo diário de quem pediu, já. Pesquisa agora mas não mexe
    no estado (não conta para os alertas nem para o histórico)."""
    mine = [w for w in active_watches(load_watches(watches_path), today) if w.get("user") == user]
    if not mine:
        raise ValueError("Ainda não estás a vigiar nenhuma viagem. Cria uma com `/vigiar`.")
    parts = []
    for w in mine:
        wc = watch_cfg(cfg, w)
        wc["search"]["workers"] = cfg["search"].get("explore_workers", 6)
        legs, _ = search_all(wc, fetch, sleep)
        parts.append(watch_block(cfg, w, build_trips(legs, wc)))
    send_summary("📊 **Resumo** – viagens mais baratas agora (por pessoa)", parts, dry_run)
    return 0


def handle_pedido(cfg: dict, req: dict, dry_run: bool = False, fetch=fetch_cheapest,
                  sleep=time.sleep, state_path: Path = STATE_PATH,
                  watches_path: Path = WATCHES_PATH, today: date | None = None) -> int:
    """Pedidos vindos do Discord: /flight, /vigiar, /vigilancias, /parar,
    /resumo, /explorar e /historico. A resposta vai para quem perguntou (DISCORD_REPLY_URL)."""
    acao = req.get("acao") or "flight"
    user = req.get("user")

    def num(key: str) -> int | None:
        return None if req.get(key) in (None, "") else int(req[key])

    try:
        if acao == "vigilancias":
            watches = active_watches(load_watches(watches_path), today)
            if not watches:
                send_discord("📋 Não há vigilâncias ativas. Cria uma com `/vigiar`.", dry_run)
                return 0
            state = load_state(state_path)
            fields = []
            for w in watches:
                seen = state.get(f"watch:{w['id']}", {}).get("last_seen")
                info = [f"de <@{w['user']}>"] if w.get("user") else []   # num cartão a menção não notifica
                if w.get("max"):
                    info.append(f"limite **{w['max']} €**")
                if seen is not None:
                    ok = " ✅" if w.get("max") and seen <= w["max"] else ""
                    info.append(f"agora **{seen:.0f} €**{ok}")
                fields.append({"name": f"#{w['id']} {w['label']}"[:256],
                               "value": " · ".join(info) or "ainda sem medições", "inline": False})
            embeds = [{"title": "📋 Vigilâncias ativas", "color": BLUE, "fields": fields[i:i + 25],
                       "footer": {"text": "Para parar uma: /parar id:N · gráfico: /historico id:N"}}
                      for i in range(0, len(fields), 25)]
            send_discord("", dry_run, embeds=embeds)
            return 0

        if acao == "parar":
            wid = num("id")
            watches = load_watches(watches_path)
            w = next((x for x in watches if x["id"] == wid), None)
            if w is None:
                raise ValueError(f"Não há nenhuma vigilância #{wid}. Vê a lista com `/vigilancias`.")
            if w.get("user") and user and w["user"] != user:
                raise ValueError(f"A vigilância #{wid} é de <@{w['user']}>; só essa pessoa a pode parar.")
            keep = [x for x in active_watches(watches, today) if x["id"] != wid]
            if not dry_run:
                save_watches(keep, watches_path)
            send_discord(f"🛑 Vigilância #{wid} parada ({w['label']}).", dry_run)
            return 0

        if acao == "resumo":
            return resumo(cfg, user, dry_run, fetch, sleep, watches_path, today)

        if acao == "historico":
            wid = num("id")
            if wid:
                w = next((x for x in load_watches(watches_path) if x["id"] == wid), None)
                if w is None:
                    raise ValueError(f"Não há nenhuma vigilância #{wid}. Vê a lista com `/vigilancias`.")
            else:   # sem id: a primeira de quem pediu
                w = next((x for x in active_watches(load_watches(watches_path), today)
                          if x.get("user") == user), None)
                if w is None:
                    raise ValueError("Ainda não estás a vigiar nenhuma viagem. Cria uma com `/vigiar`.")
                wid = w["id"]
            raw = load_state(state_path).get(f"watch:{wid}", {}).get("trend", {}).get("series", [])
            points = [(datetime.fromisoformat(a), float(b)) for a, b in raw]
            title, limit = f"Vigilância #{wid}: melhor preço por pessoa", w.get("max")
            head = f"📉 **Histórico da vigilância #{wid}** ({w['label']})"
            if len(points) < 2:
                raise ValueError("Ainda não há medições suficientes para um gráfico (são feitas 3x por dia).")
            send_discord_file(f"{head}\n{series_summary(points)}", price_chart(points, title, limit),
                              "historico.png", dry_run)
            return 0

        if acao == "explorar":
            return explore(cfg, req, num, dry_run, fetch, sleep, today)

        rc = apply_request(cfg, req.get("ida"), req.get("volta"), num("top"), num("sair_depois"),
                           destino=req.get("destino"), chegar_ate=num("chegar_ate"),
                           origem=req.get("origem"), today=today, quando=req.get("quando"),
                           bagagem=req.get("bagagem"), pessoas=num("pessoas"), noites=req.get("noites"))

        if acao == "flight":
            return run(rc, request_title(rc, req.get("destino")), dry_run=dry_run, fetch=fetch, sleep=sleep)

        if acao == "vigiar":
            limit = num("max")      # opcional: sem limite só aparece no resumo
            if limit is not None and limit <= 0:
                raise ValueError("O preço máximo (max) tem de ser maior que 0.")
            watches = active_watches(load_watches(watches_path), today)
            if sum(1 for x in watches if x.get("user") == user) >= MAX_WATCHES:
                raise ValueError(f"Já tens {MAX_WATCHES} vigilâncias ativas. Para uma com `/parar` primeiro.")
            w = {
                "id": max((x["id"] for x in load_watches(watches_path)), default=0) + 1,
                "user": user,
                "label": request_title(rc, req.get("destino"), with_top=False),
                "max": limit,
                "origin": rc["origin"],
                "airports": list(rc["airports"]),
                "roundtrip": rc["roundtrip_airports"],
                "search_origins": rc["search_origins"],
                "dates": rc["dates"],
                "carry_on_bags": rc["search"]["carry_on_bags"],
                "passengers": rc["search"]["passengers"],
                "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            legs, _ = search_all(watch_cfg(cfg, w), fetch, sleep)
            trips = build_trips(legs, watch_cfg(cfg, w))
            best = trips[0] if trips else None
            if best and limit and best.total <= limit:
                w["alerted_at_creation"] = best.total
            if not dry_run:
                save_watches(watches + [w], watches_path)
            if limit:
                body = (f"👀 **Vigilância #{w['id']} criada**: {w['label']}, até {limit} €/pessoa.\n"
                        "Vou ver 3 vezes por dia e aviso no canal quando baixar do limite "
                        "(e se o preço começar a subir).")
            else:
                body = (f"👀 **Vigilância #{w['id']} criada**: {w['label']}.\n"
                        "Vou ver 3 vezes por dia e avisar se o preço começar a subir ou chegar a um mínimo.")
            body += " Aparece no teu resumo diário e em `/resumo`."
            if best:
                state_txt = ""
                if limit:
                    state_txt = ", ✅ já está abaixo do limite!" if best.total <= limit else \
                        ", ainda acima do limite."
                body += f"\n\nAgora o melhor está a **{best.total:.0f} €/pessoa**{state_txt}"
                color = GREEN if limit and best.total <= limit else BLUE
                wc = watch_cfg(cfg, w)
                embeds = [trip_embed(best, wc, color=color, stays=find_stays([best], wc))]
            else:
                body += "\n\nPara já não encontrei voos para essas datas."
                embeds = []
            send_discord(body, dry_run, embeds=embeds)
            return 0

        raise ValueError(f"Ação desconhecida: {acao}")
    except ValueError as e:
        # erro de quem pediu (datas, destino...): responde, mas o workflow não falha
        send_discord(f"❌ {e}", dry_run)
        return 0


def explore(cfg: dict, req: dict, num, dry_run: bool, fetch=fetch_cheapest,
            sleep=time.sleep, today: date | None = None) -> int:
    """/explorar: testa os destinos de `explore` no config para as datas pedidas
    e devolve o ranking do mais barato para o mais caro (melhor viagem de cada cidade)."""
    cities: dict[str, list[str]] = cfg["explore"]
    codes = list(dict.fromkeys(c for cs in cities.values() for c in cs))
    if req.get("quando") and parse_window(req["quando"], today):
        raise ValueError("No /explorar não dá para usar datas flexíveis (seriam pesquisas demais para "
                         "tantos destinos). Usa fins de semana, feriados ou ida/volta; ou o /flight "
                         "com um destino e quando:'entre 20/04 e 30/04'.")
    rc = apply_request(cfg, req.get("ida"), req.get("volta"), 1, num("sair_depois"),
                       destino=",".join(codes), chegar_ate=num("chegar_ate"), origem=req.get("origem"),
                       today=today, quando=req.get("quando"), bagagem=req.get("bagagem"),
                       pessoas=num("pessoas"))
    rc["roundtrip_airports"] = []           # poupa pesquisas: só idas soltas
    rc["search"] = {**rc["search"], "options_per_search": 1,
                    "workers": cfg["search"].get("explore_workers", 6)}
    legs, _ = search_all(rc, fetch, sleep)

    results = []
    for city, cs in cities.items():
        sub = {**rc, "airports": {c: {"name": c, "ground_cost": 0} for c in cs}, "roundtrip_airports": []}
        trips = build_trips([leg for leg in legs if leg.to in cs or leg.frm in cs], sub)
        if trips:
            results.append((city, cs, trips[0], sub))
    results.sort(key=lambda r: r[2].total)
    limit = num("max")
    if limit:
        results = [r for r in results if r[2].total <= limit]
    top = results[: num("top") or 10]

    when = request_title(rc, None, with_top=False).split(", ", 1)[1]
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}

    def stops(leg: Leg) -> str:
        return "direto" if leg.stops == 0 else f"{leg.stops} escala" + ("s" if leg.stops > 1 else "")

    fields = []
    for i, (city, _, trip, sub) in enumerate(top, 1):
        out, ret = trip.out, trip.ret
        label = (rc["dates"].get("labels") or {}).get(trip.key)
        fields.append({
            "name": f"{medals.get(i, f'{i}.')} {city} · {money(trip.total)}"[:256],
            "value": (f"{fmt_day(out.day)} → {fmt_day(trip.ret_day)}" + (f" · 🎉 {label}" if label else "")
                      + f"\n🛫 {out.frm} → {out.to} · {out.airlines} · {stops(out)}"
                      + (f" · {out.depart}" if out.depart else "")
                      + f"\n🛬 {ret.frm} → {ret.to} · {ret.airlines} · {stops(ret)}"
                      + f"\n[Google Flights ida]({out.google_flights_url()}) · "
                        f"[volta]({ret.google_flights_url()})")[:1024],
            "inline": False})
    # até 10 destinos por cartão (o Discord limita o tamanho de cada mensagem)
    embeds = [{"color": BLUE, "fields": fields[i:i + 10]} for i in range(0, len(fields), 10)] or [{"color": BLUE}]
    embeds[0].update(title="🌍 Para onde é mais barato?", description=f"{when}\npor pessoa, ida e volta")
    if not top:
        embeds[0]["description"] += "\n\nNão encontrei nada" + (f" abaixo de {limit} €." if limit
                                                                 else " para essas datas.")
    else:
        embeds[-1]["footer"] = {"text": "👀 Carrega num botão para vigiar um destino"}
    rows = button_rows([watch_button(f"👀 {city}", trip, sub, ",".join(cs))
                        for city, cs, trip, sub in top[:5]])
    send_discord("", dry_run, rows, embeds=embeds)
    return 0


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Carrega o .env local (se existir) sem dependências extra."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main() -> int:
    load_dotenv()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="não envia nada nem grava estado")
    p.add_argument("--summary", action="store_true", help="envia o top N em vez de alertas")
    p.add_argument("--test-discord", action="store_true", help="envia mensagem de teste")
    p.add_argument("--backup", action="store_true", help="envia a cópia de segurança de data/ ao Discord")
    p.add_argument("--config", default=str(CONFIG_PATH))
    p.add_argument("--ida", help="pedido à medida: dia ou intervalo de ida, ex. '23/04' ou '23/04 a 24/04'")
    p.add_argument("--volta", help="pedido à medida: dia ou intervalo de volta")
    p.add_argument("--top", type=int, help="pedido à medida: quantas viagens mostrar (por defeito 3)")
    p.add_argument("--hora", type=int, help="pedido à medida: só idas a partir desta hora (ex. 17)")
    p.add_argument("--chegar-ate", type=int, help="pedido à medida: voltas a chegar a casa até esta hora")
    p.add_argument("--destino", help="pedido à medida: cidade ou código(s), ex. Madrid ou MAD,BCN")
    p.add_argument("--origem", help="pedido à medida: aeroporto de partida (por defeito o do config)")
    p.add_argument("--quando", help="pedido à medida: ex. 'fins de semana de novembro'")
    p.add_argument("--bagagem", help="pedido à medida: 'cabine' para incluir mala de cabine")
    p.add_argument("--noites", help="datas flexíveis: nº de noites, ex. 4 ou 3-5")
    p.add_argument("--pedido-json", help="pedido vindo do Discord (/flight, /vigiar...), em JSON")
    args = p.parse_args()

    if args.test_discord:
        send_discord("✅ FlightBot: ligação ao Discord a funcionar.")
        return 0
    if args.backup:
        return backup(dry_run=args.dry_run)
    cfg = load_config(Path(args.config))

    if args.pedido_json:
        req = json.loads(args.pedido_json)
        if req.get("app_id") and req.get("token"):
            os.environ["DISCORD_REPLY_URL"] = (
                f"https://discord.com/api/v10/webhooks/{req['app_id']}/{req['token']}")
        return handle_pedido(cfg, req, dry_run=args.dry_run)

    if args.ida or args.volta or args.destino or args.quando:
        req = {"acao": "flight", "ida": args.ida, "volta": args.volta, "destino": args.destino,
               "origem": args.origem, "top": args.top, "sair_depois": args.hora,
               "chegar_ate": args.chegar_ate, "quando": args.quando, "bagagem": args.bagagem,
               "noites": args.noites}
        return handle_pedido(cfg, req, dry_run=args.dry_run)

    return run_watches(cfg, dry_run=args.dry_run, summary=args.summary)


def request_title(cfg: dict, destino: str | None, with_top: bool = True) -> str:
    d = cfg["dates"]

    def span(a: str, b: str) -> str:
        return fmt_day(a) if a == b else f"{fmt_day(a)} a {fmt_day(b)}"

    codes = ", ".join(cfg["airports"])
    if search_origins(cfg) and destino:
        cfg = {**cfg, "origin": "/".join([cfg["origin"], *search_origins(cfg)])}
    if is_country(destino):
        where = f"{cfg['origin']} ⇄ {destino.strip().title()} ({codes})"
    else:
        where = f"{cfg['origin']} ⇄ {codes}"
    if d.get("labels"):
        when = "pontes e feriados: " + ", ".join(
            f"{d['labels'][f'{o}>{r}']} ({fmt_day(o)} → {fmt_day(r)})" for o, r in d["pairs"])
    elif d.get("pairs"):
        when = "fins de semana " + ", ".join(fmt_day(o, weekday=False) for o, _ in d["pairs"]) + " (sex → dom)"
    elif d.get("flexible"):
        lo, hi = d["min_nights"], d["max_nights"]
        nights = f"{lo} noite{'s' if lo != 1 else ''}" if lo == hi else f"{lo} a {hi} noites"
        when = f"datas flexíveis entre {fmt_day(d['outbound'][0])} e {fmt_day(d['return'][1])}, {nights}"
    else:
        when = f"{span(*d['outbound'])} → {span(*d['return'])}"
    title = f"{where}, {when}"
    if with_top:
        title += f", top {cfg['alerts']['summary_top_n']}"
    if cfg["search"].get("carry_on_bags"):
        title += ", com mala de cabine"
    hours = {v for v in d.get("earliest_departure", {}).values()}
    if hours:
        title += f", ida a partir das {hours.pop()}h"
    hours = {v for v in d.get("latest_arrival", {}).values()}
    if hours:
        title += f", volta a chegar até às {hours.pop()}h"
    return title


if __name__ == "__main__":
    sys.exit(main())
