"""Mensagens do Discord: os cartões (embeds) de cada viagem, o envio pelo
webhook (partido pelos limites do Discord) e o gráfico do /historico."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import requests

from alojamento import StayPrices
from datas import fmt_day
from lugares import AIRPORT_CITY
from voos import Leg, Trip, earliest_hour, latest_arrival, origin_codes, origin_info

ROOT = Path(__file__).resolve().parent.parent


# cores da barra lateral dos cartões (embeds)
BLUE, GREEN, ORANGE = 0x5865F2, 0x57F287, 0xE67E22


def money(value: float, currency: str = "EUR") -> str:
    return f"{value:.0f} €" if currency == "EUR" else f"{value:.0f} {currency}"


def leg_field(label: str, leg: Leg, ground: float, cfg: dict, home: float = 0) -> tuple[dict, list[str]]:
    """Um voo como coluna do cartão. Devolve (campo, notas de transporte para o rodapé)."""
    names = cfg["airports"]
    outbound = leg.frm in origin_codes(cfg)
    other = leg.to if outbound else leg.frm
    cur = leg.currency
    stops = "direto" if leg.stops == 0 else f"{leg.stops} escala" + ("s" if leg.stops > 1 else "")
    if leg.ret_day:
        name = f"🔁 {label} · {fmt_day(leg.day)} → {fmt_day(leg.ret_day)}"
        route = f"{leg.frm} ⇄ {leg.to}"
    else:
        name = f"{'🛫' if outbound else '🛬'} {label} · {fmt_day(leg.day)}"
        route = f"{leg.frm} → {leg.to}"
    lines = [f"**{route}** · **{money(leg.price, cur)}**", f"{leg.airlines} · {stops}"]
    if leg.depart:
        hours = leg.depart + (f" → {leg.arrive}" if leg.arrive and not outbound else "")
        lines.append(f"🕒 {hours}" + (" (ida)" if leg.ret_day else ""))
    notes = []
    if home:
        airport = leg.frm if outbound else leg.to
        info, home_name = origin_info(cfg, airport), cfg.get("origin_name", cfg["origin"])
        hop = f"{home_name} → {info['name']}" if outbound else f"{info['name']} → {home_name}"
        lines.append(f"🚆 +{money(home, cur)} {hop}")
        if info.get("ground_time"):
            notes.append(f"🚆 {home_name} ⇄ {info['name']}: {info['ground_time']}")
    if ground:
        each_way = " cada sentido" if leg.ret_day else ""
        lines.append(f"🚆 +{money(ground, cur)} comboio/autocarro{each_way}")
        where = names.get(other, {})
        if where.get("ground_time"):
            notes.append(f"🚆 {where.get('name', other)} ({other}): {where['ground_time']}")
    lines.append(f"[Google Flights]({leg.google_flights_url()})")
    return {"name": name[:256], "value": "\n".join(lines)[:1024], "inline": True}, notes


def stay_query(trip: Trip, cfg: dict) -> tuple[str, str, str, int] | None:
    """(cidade, entrada, saída, pessoas) para procurar alojamento, ou None se não
    se souber a cidade."""
    city = cfg.get("stay_city") or AIRPORT_CITY.get(trip.out.to)
    return (city, trip.out.day, trip.ret_day, cfg["search"]["passengers"]) if city else None


def stay_links(trip: Trip, cfg: dict, prices: StayPrices | None = None) -> dict | None:
    """Campo '🏨 Alojamento em Amsterdam': o preço do Airbnb (se o tivermos) e os
    links do Booking e do Airbnb já com as datas da viagem."""
    q = stay_query(trip, cfg)
    if not q:
        return None
    city, ci, co, n = q
    booking = (f"https://www.booking.com/searchresults.pt-pt.html?ss={quote(city)}&checkin={ci}&checkout={co}"
               f"&group_adults={n}&no_rooms=1")
    airbnb = f"https://www.airbnb.pt/s/{quote(city)}/homes?checkin={ci}&checkout={co}&adults={n}"
    lines = []
    if prices:
        nights = trip.nights or 1
        c = prices.cheapest
        lines.append(f"Airbnb desde **[{money(c.total)}]({c.url})** ({money(c.total / nights)}/noite)")
        if prices.good and prices.good != c:
            g = prices.good
            stars = f"{g.rating:.2f}".rstrip("0").rstrip(".").replace(".", ",")
            lines.append(f"bem avaliado: **[{money(g.total)}]({g.url})** ★ {stars} ({g.reviews})")
        lines.append(f"total para {n}, {nights} noite{'s' if nights != 1 else ''}")
    lines.append(f"[Booking]({booking}) · [Airbnb]({airbnb})")
    return {"name": f"🏨 Alojamento em {city}", "value": "\n".join(lines)[:1024], "inline": False}


def trip_embed(trip: Trip, cfg: dict, rank: int | None = None, color: int = BLUE,
               stays: dict | None = None) -> dict:
    """Uma viagem como cartão do Discord: preço e datas no título, ida e volta
    lado a lado, alojamento por baixo e o transporte em terra no rodapé.
    `stays`: preços de alojamento já pesquisados, por stay_query()."""
    n = cfg["search"]["passengers"]
    cur = trip.out.currency
    num = f"{rank}. " if rank else ""
    title = f"✈️ {num}{money(trip.total, cur)}/pessoa · {fmt_day(trip.out.day)} → {fmt_day(trip.ret_day)}"
    nights = f"{trip.nights} noite" + ("s" if trip.nights != 1 else "")
    desc = f"{nights} · ≈ **{money(trip.total * n, cur)}** para {n}" if n > 1 else nights
    label = (cfg["dates"].get("labels") or {}).get(trip.key)
    if label:
        desc += f" · 🎉 {label}"
    prices = (stays or {}).get(stay_query(trip, cfg))
    if prices:
        with_stay = trip.total + prices.cheapest.total / n
        desc += f"\n✈️ + 🏨 desde **{money(with_stay, cur)}/pessoa** (voos + Airbnb mais barato)"
    if trip.ret is None:
        legs = [leg_field("Ida e volta", trip.out, trip.ground_out, cfg)]
    else:
        legs = [leg_field("Ida", trip.out, trip.ground_out, cfg, trip.home_out),
                leg_field("Volta", trip.ret, trip.ground_ret, cfg, trip.home_ret)]
    fields = [f for f, _ in legs]
    stay = stay_links(trip, cfg, prices)
    if stay:
        fields.append(stay)
    embed = {"title": title[:256], "description": desc, "color": color, "fields": fields}
    notes = list(dict.fromkeys(note for _, ns in legs for note in ns))
    if notes:
        embed["footer"] = {"text": "\n".join(notes)[:2048]}
    return embed


def embed_size(e: dict) -> int:
    return (len(e.get("title", "")) + len(e.get("description", "")) + len(e.get("footer", {}).get("text", ""))
            + sum(len(f["name"]) + len(f["value"]) for f in e.get("fields", [])))


def embed_text(e: dict) -> str:
    """O cartão em texto simples (para o --dry-run e os testes)."""
    parts = [e.get("title", ""), e.get("description", "")]
    parts += [f"{f['name']}\n{f['value']}" for f in e.get("fields", [])]
    if e.get("footer"):
        parts.append(e["footer"]["text"])
    return "\n".join(p for p in parts if p)


def split_embeds(embeds: list[dict], limit: int = 5800, per_message: int = 10) -> list[list[dict]]:
    """O Discord aceita até 10 cartões e 6000 caracteres (somando todos) por mensagem."""
    chunks: list[list[dict]] = []
    current: list[dict] = []
    size = 0
    for e in embeds:
        s = embed_size(e)
        if current and (len(current) >= per_message or size + s > limit):
            chunks.append(current)
            current, size = [], 0
        current.append(e)
        size += s
    if current:
        chunks.append(current)
    return chunks


def split_message(text: str, limit: int = 1900) -> list[str]:
    """Parte o texto em mensagens até `limit` caracteres (o Discord aceita 2000),
    cortando só entre parágrafos para não partir uma viagem ao meio."""
    chunks: list[str] = []
    current = ""
    for para in text.split("\n\n"):
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        # parágrafo sozinho maior que o limite: último recurso, corta à bruta
        while len(para) > limit:
            chunks.append(para[:limit])
            para = para[limit:]
        current = para
    if current:
        chunks.append(current)
    return chunks


def discord_url() -> str:
    # DISCORD_REPLY_URL: resposta a um comando (vai para quem perguntou)
    url = os.environ.get("DISCORD_REPLY_URL") or os.environ.get("DISCORD_WEBHOOK_URL")
    if not url:
        raise RuntimeError("Falta a variável de ambiente DISCORD_WEBHOOK_URL")
    return url


def send_discord(text: str, dry_run: bool = False, components: list | None = None,
                 embeds: list[dict] | None = None) -> None:
    """Envia texto (partido em mensagens de até 2000 caracteres) e, a seguir, os
    cartões (`embeds`, partidos pelos limites do Discord). Os botões
    (`components`) vão na última mensagem e só funcionam nas respostas a comandos.
    As menções (<@id>) têm de ir no texto: dentro de um cartão não notificam."""
    if dry_run:
        print("[dry-run] Discord:\n" + text + "\n")
        for e in embeds or []:
            print("[dry-run] ┃ " + embed_text(e).replace("\n", "\n[dry-run] ┃ ") + "\n")
        for row in components or []:
            print("[dry-run] botões:", [b["label"] for b in row["components"]])
        return
    url = discord_url()
    bodies = [{"content": chunk} for chunk in split_message(text)] if text else []
    for i, group in enumerate(split_embeds(embeds or [])):
        if i == 0 and bodies:
            bodies[-1]["embeds"] = group          # os primeiros cartões vão com o fim do texto
        else:
            bodies.append({"embeds": group})
    if components and bodies:
        bodies[-1]["components"] = components
    for body in bodies:
        body["allowed_mentions"] = {"parse": ["users"]}
        r = requests.post(url, json=body, timeout=15)
        if r.status_code == 400 and "components" in body:   # webhook normal não aceita botões
            body = {k: v for k, v in body.items() if k != "components"}
            r = requests.post(url, json=body, timeout=15)
        if r.status_code == 429:                            # demasiadas mensagens seguidas: espera e repete
            time.sleep(min(float(r.headers.get("Retry-After", 2)), 30))
            r = requests.post(url, json=body, timeout=15)
        if r.status_code >= 400:
            print(f"Discord recusou a mensagem ({r.status_code}): {r.text[:300]}")
        r.raise_for_status()
        time.sleep(0.5)


def send_discord_file(text: str, data: bytes, filename: str, dry_run: bool = False,
                      mime: str = "image/png", url: str | None = None) -> None:
    if dry_run:
        out = ROOT / filename
        out.write_bytes(data)
        print(f"[dry-run] Discord:\n{text}\n[dry-run] ficheiro guardado em {out}")
        return
    r = requests.post(url or discord_url(), data={"payload_json": json.dumps({"content": text})},
                      files={"files[0]": (filename, data, mime)}, timeout=30)
    r.raise_for_status()


def watch_button(label: str, trip: Trip, cfg: dict, destino: str | None = None) -> dict | None:
    """Botão "👀 Vigiar" que abre a janela do preço máximo (tratada no worker).
    O custom_id leva tudo o que é preciso para criar a vigilância (máx. 100)."""
    req = cfg.get("request", {})
    hour = earliest_hour(cfg, trip.out.day) or ""
    arrive = latest_arrival(cfg, trip.ret_day)
    origem = (req.get("origem") or "").replace("|", " ")
    for dest in (destino or req.get("destino") or "", ",".join(cfg["airports"])):
        dest = dest.replace("|", " ").strip()
        cid = (f"v|{dest}|{trip.out.day}|{trip.ret_day}|{hour}|{'' if arrive is None else arrive}"
               f"|{cfg['search'].get('carry_on_bags', 0)}|{origem}")
        if dest and len(cid) <= 99:
            return {"type": 2, "style": 2, "label": label[:80], "custom_id": cid}
    return None


def button_rows(buttons: list) -> list:
    buttons = [b for b in buttons if b][:25]
    return [{"type": 1, "components": buttons[i:i + 5]} for i in range(0, len(buttons), 5)]


def price_chart(points: list[tuple[datetime, float]], title: str, limit: float | None = None) -> bytes:
    """PNG com a evolução do melhor preço. Fundo escuro como o do Discord, uma
    linha de 2px, pontos no mínimo e no valor atual, e o limite como referência."""
    import io

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    surface, ink, ink2, grid, series = "#1a1a19", "#f0efec", "#c3c2b7", "#2f2f2d", "#3987e5"
    xs, ys = [x for x, _ in points], [y for _, y in points]
    fig, ax = plt.subplots(figsize=(10, 4.6), dpi=110)
    fig.patch.set_facecolor(surface)
    ax.set_facecolor(surface)
    ax.plot(xs, ys, color=series, lw=2, solid_joinstyle="round", solid_capstyle="round", zorder=2)

    i_min = min(range(len(ys)), key=lambda i: (ys[i], -i))
    marks = {len(ys) - 1: f"agora {ys[-1]:.0f} €"}
    if i_min != len(ys) - 1:
        marks[i_min] = f"mínimo {ys[i_min]:.0f} €"
    else:
        marks[i_min] = f"agora {ys[-1]:.0f} € (o mínimo)"
    for i, text in marks.items():
        ax.scatter([xs[i]], [ys[i]], s=70, color=series, edgecolors=surface, linewidths=2, zorder=3)
        ax.annotate(text, (xs[i], ys[i]), xytext=(0, 10), textcoords="offset points",
                    ha="right" if i == len(ys) - 1 else "center", color=ink, fontsize=10)

    low, high = min(ys), max(ys)
    if limit is not None:
        ax.axhline(limit, color=ink2, lw=1, alpha=0.7, zorder=1)
        ax.annotate(f"limite {limit:.0f} €", (xs[0], limit), xytext=(4, 4), textcoords="offset points",
                    color=ink2, fontsize=9)
        low, high = min(low, limit), max(high, limit)
    pad = max(8, (high - low) * 0.15)
    ax.set_ylim(low - pad, high + pad * 1.6)

    ax.set_title(title, loc="left", color=ink, fontsize=13, pad=12)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:.0f} €"))
    locator = mdates.AutoDateLocator(minticks=3, maxticks=8)
    ax.xaxis.set_major_locator(locator)
    # com poucos dias de dados as marcas caem no mesmo dia: mostra também a hora
    short = (xs[-1] - xs[0]).days < 4
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d/%m %Hh" if short else "%d/%m"))
    ax.tick_params(colors=ink2, labelsize=9, length=0)
    ax.grid(axis="y", color=grid, lw=1)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(grid)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=surface)
    plt.close(fig)
    return buf.getvalue()


def series_summary(points: list[tuple[datetime, float]]) -> str:
    ys = [y for _, y in points]
    i_min = min(range(len(ys)), key=lambda i: ys[i])
    first = points[0][0].date().isoformat()
    return (f"Agora **{ys[-1]:.0f} €** · mínimo {ys[i_min]:.0f} € ({fmt_day(points[i_min][0].date().isoformat())}) · "
            f"máximo {max(ys):.0f} € · {len(ys)} medições desde {fmt_day(first)}")
