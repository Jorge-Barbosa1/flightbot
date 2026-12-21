"""Alojamento: preços do Airbnb para a cidade e as datas de cada viagem.

O Airbnb mete os resultados da pesquisa em JSON dentro da página
(`data-deferred-state-0`), com o preço total da estadia já com taxas. Lemos a
primeira página (~18 casas, pela ordem do Airbnb) e ficamos com a mais barata e
a mais barata bem avaliada. O Booking bloqueia pedidos automáticos, por isso
fica só o link.

Qualquer falha (bloqueio, página mudada) devolve None: o cartão mostra só os
links, nunca deixa de sair por causa disto.
"""
from __future__ import annotations

import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import quote

GOOD_RATING = 4.7       # "bem avaliado": pelo menos 4,7 estrelas
GOOD_REVIEWS = 20       # ... e pelo menos 20 avaliações


@dataclass(frozen=True)
class Stay:
    total: int           # preço total da estadia (todas as noites, todas as pessoas)
    title: str           # ex. "Apartamento em Chamartín"
    rating: float | None
    reviews: int
    url: str             # página da casa, já com as datas


@dataclass(frozen=True)
class StayPrices:
    cheapest: Stay
    good: Stay | None    # a mais barata bem avaliada (None se não houver)
    count: int           # quantas casas foram vistas


def search_url(city: str, checkin: str, checkout: str, adults: int) -> str:
    return (f"https://www.airbnb.pt/s/{quote(city)}/homes?checkin={checkin}&checkout={checkout}"
            f"&adults={adults}&currency=EUR")


def _number(text: str) -> int | None:
    """'1 234 €' / '369 €' / '404,70 €' -> 1234 / 369 / 405."""
    digits = re.sub(r"[^\d,]", "", text or "")
    if not digits:
        return None
    return round(float(digits.replace(",", ".")))


def _price(result: dict) -> int | None:
    line = (result.get("structuredDisplayPrice") or {}).get("primaryLine") or {}
    for key in ("discountedPrice", "price"):           # com desconto, o preço a pagar é o descontado
        for comp in line.get("orderedComponents") or [line]:
            if comp.get(key):
                return _number(comp[key])
    return None


def _rating(result: dict) -> tuple[float | None, int]:
    """'4,83 (1390)' -> (4.83, 1390); 'Novo' -> (None, 0)."""
    m = re.match(r"\s*(\d+[,.]\d+)\s*\((\d+)\)", result.get("avgRatingLocalized") or "")
    return (float(m.group(1).replace(",", ".")), int(m.group(2))) if m else (None, 0)


def _room_url(result: dict, checkin: str, checkout: str, adults: int) -> str | None:
    raw = ((result.get("demandStayListing") or {}).get("id")) or ""
    try:
        room = base64.b64decode(raw).decode().rsplit(":", 1)[-1]   # "DemandStayListing:123" -> "123"
    except ValueError:
        return None
    if not room.isdigit():
        return None
    return f"https://www.airbnb.pt/rooms/{room}?check_in={checkin}&check_out={checkout}&adults={adults}"


def parse_stays(html: str, checkin: str, checkout: str, adults: int) -> StayPrices | None:
    m = re.search(r'<script id="data-deferred-state-0"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
        results = (data["niobeClientData"][0][1]["data"]["presentation"]["staysSearch"]
                   ["results"]["searchResults"])
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    stays = []
    for r in results:
        price, url = _price(r), _room_url(r, checkin, checkout, adults)
        if not price or not url:
            continue
        rating, reviews = _rating(r)
        stays.append(Stay(price, r.get("title") or "Casa", rating, reviews, url))
    if not stays:
        return None
    stays.sort(key=lambda s: s.total)
    good = next((s for s in stays if s.rating and s.rating >= GOOD_RATING and s.reviews >= GOOD_REVIEWS), None)
    return StayPrices(stays[0], good, len(stays))


def fetch_stays(city: str, checkin: str, checkout: str, adults: int) -> StayPrices | None:
    try:
        from primp import Client
        client = Client(impersonate="chrome_145", impersonate_os="macos", referer=True,
                        cookie_store=True, timeout=25)
        html = client.get(search_url(city, checkin, checkout, adults)).text
        return parse_stays(html, checkin, checkout, adults)
    except Exception as e:  # noqa: BLE001 - o alojamento é um extra: nunca rebenta a mensagem
        print(f"  ! Airbnb {city} {checkin}->{checkout}: {type(e).__name__}: {str(e)[:120]}")
        return None


def fetch_many(queries: list[tuple[str, str, str, int]], fetch=fetch_stays,
               workers: int = 4) -> dict[tuple[str, str, str, int], StayPrices | None]:
    """Várias pesquisas (cidade, entrada, saída, pessoas) ao mesmo tempo, sem repetir."""
    unique = list(dict.fromkeys(queries))
    if not unique:
        return {}
    with ThreadPoolExecutor(min(workers, len(unique))) as pool:
        return dict(zip(unique, pool.map(lambda q: fetch(*q), unique)))
