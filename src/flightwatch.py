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
    python src/flightwatch.py --pedido-json '{"acao": "flight", "destino": "MAD", ...}'  # vindo do Discord

Outros comandos do Discord: /explorar (para onde é mais barato?) e /historico
(gráfico da evolução do preço). Os comandos chegam pelo bot (src/bot.py).
"""
from __future__ import annotations

import argparse
import io
import itertools
import json
import os
import re
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"
STATE_PATH = ROOT / "data" / "state.json"
WATCHES_PATH = ROOT / "data" / "watches.json"
MAX_WATCHES = 10     # por pessoa

MONTHS_PT = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


# ---------------------------------------------------------------- modelos
@dataclass(frozen=True)
class Leg:
    """O voo mais barato encontrado para essa rota e dia. Só ida, ou ida e
    volta na mesma companhia se `ret_day` estiver preenchido."""
    frm: str
    to: str
    day: str             # YYYY-MM-DD
    price: float         # por pessoa (ida e volta, se ret_day)
    airlines: str
    stops: int           # escalas na ida
    currency: str
    ret_day: str | None = None
    adults: int = 1      # para quantas pessoas foi pesquisado (o preço é por pessoa)
    depart: str = ""     # HH:MM de partida do primeiro voo
    arrive: str = ""     # HH:MM de chegada do último voo (só nos voos só de ida)

    @property
    def key(self) -> str:
        return f"{self.frm}-{self.to}|{self.day}" + (f"|{self.ret_day}" if self.ret_day else "")

    def google_flights_url(self) -> str:
        """Link para abrires a pesquisa equivalente no Google Flights."""
        from fast_flights import FlightQuery, Passengers, create_query

        flights = [FlightQuery(date=self.day, from_airport=self.frm, to_airport=self.to)]
        if self.ret_day:
            flights.append(FlightQuery(date=self.ret_day, from_airport=self.to, to_airport=self.frm))
        q = create_query(
            flights=flights,
            trip="round-trip" if self.ret_day else "one-way",
            passengers=Passengers(adults=self.adults),
            currency=self.currency,
            language="pt-PT",
        )
        return q.url()


@dataclass(frozen=True)
class Trip:
    """Ida + volta, com o custo estimado de comboio/autocarro até Amesterdão.

    Se `ret` for None, `out` é um bilhete de ida e volta na mesma companhia.
    """
    out: Leg
    ret: Leg | None
    ground_out: float    # do aeroporto de chegada até Amesterdão
    ground_ret: float    # de Amesterdão até ao aeroporto de partida
    home_out: float = 0  # de casa (Porto) até outro aeroporto de partida (ex. Lisboa)
    home_ret: float = 0  # desse aeroporto de volta a casa

    @property
    def ret_day(self) -> str:
        return self.ret.day if self.ret else self.out.ret_day

    @property
    def key(self) -> str:
        return f"{self.out.day}>{self.ret_day}"

    @property
    def total(self) -> float:
        flights = self.out.price + (self.ret.price if self.ret else 0)
        return flights + self.ground_out + self.ground_ret + self.home_out + self.home_ret

    @property
    def nights(self) -> int:
        return (date.fromisoformat(self.ret_day) - date.fromisoformat(self.out.day)).days


# ---------------------------------------------------------------- config
def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def daterange(start: str, end: str) -> list[str]:
    d0, d1 = date.fromisoformat(str(start)), date.fromisoformat(str(end))
    return [(d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]


def date_pairs(cfg: dict) -> list[tuple[str, str]]:
    """(ida, volta) respeitando o nº mínimo/máximo de noites, ou a lista
    explícita em `dates.pairs` (ex. fins de semana)."""
    if cfg["dates"].get("pairs"):
        return [tuple(p) for p in cfg["dates"]["pairs"]]
    lo, hi = cfg["dates"]["min_nights"], cfg["dates"]["max_nights"]
    return [
        (o, r)
        for o, r in itertools.product(daterange(*cfg["dates"]["outbound"]),
                                      daterange(*cfg["dates"]["return"]))
        if lo <= (date.fromisoformat(r) - date.fromisoformat(o)).days <= hi
    ]


def search_origins(cfg: dict) -> dict[str, list[str] | None]:
    """Outros aeroportos de partida -> para que destinos (None = todos).
    Nas vigilâncias vem de `search_origins`; senão, os `extra_origins` do config."""
    if "search_origins" in cfg:
        return cfg["search_origins"] or {}
    return cfg.get("extra_origins") or {}


def origin_codes(cfg: dict) -> set[str]:
    return {cfg["origin"], *search_origins(cfg)}


def origin_info(cfg: dict, code: str) -> dict:
    """Transporte de casa até esse aeroporto (custo por pessoa e sentido, horas a mais)."""
    if code == cfg["origin"]:
        return {"name": cfg.get("origin_name", code), "ground_cost": 0, "lead_hours": 0}
    return {"name": code, "ground_cost": 0, "lead_hours": 0, **(cfg.get("origins") or {}).get(code, {})}


def home_cost(cfg: dict, code: str) -> float:
    return float(origin_info(cfg, code).get("ground_cost", 0))


def build_searches(cfg: dict) -> list[tuple[str, str, str, str | None]]:
    """(de, para, dia, volta): idas Porto -> cada aeroporto, voltas cada
    aeroporto -> Porto (volta = None), o mesmo a partir das outras origens, e
    ida e volta nos `roundtrip_airports`."""
    pairs = date_pairs(cfg)
    out_days = sorted({o for o, _ in pairs})
    ret_days = sorted({r for _, r in pairs})
    origin, airports = cfg["origin"], list(cfg["airports"])
    searches = [(origin, a, d, None) for d in out_days for a in airports]
    searches += [(a, origin, d, None) for d in ret_days for a in airports]
    for extra, only in search_origins(cfg).items():
        dests = [a for a in airports if only is None or a in only]
        searches += [(extra, a, d, None) for d in out_days for a in dests]
        searches += [(a, extra, d, None) for d in ret_days for a in dests]
    searches += [(origin, a, o, r) for o, r in pairs for a in cfg.get("roundtrip_airports", [])]
    limit = cfg.get("max_queries_per_run")
    return searches[:limit] if limit else searches


def parse_day(text: str, today: date | None = None) -> str:
    """'23/04', '23/04/2027' ou '2027-04-23' -> '2027-04-23'. Sem ano, usa a
    próxima vez que esse dia acontece (a contar de hoje)."""
    text = text.strip()
    if "-" in text:
        return date.fromisoformat(text).isoformat()
    parts = [int(x) for x in text.split("/")]
    d, m = parts[0], parts[1]
    if len(parts) > 2:
        y = parts[2]
        return date(y + 2000 if y < 100 else y, m, d).isoformat()
    today = today or date.today()
    candidate = date(today.year, m, d)
    return (candidate if candidate >= today else date(today.year + 1, m, d)).isoformat()


# palavras que se podem escrever junto às datas (ex. "tarde 23/10", "early 25/10")
LATE_WORDS = {"tarde", "late", "noite", "night", "evening"}
EARLY_WORDS = {"cedo", "early", "manha", "manhã", "morning"}
LATE_HOUR = 17       # "tarde" na ida = sair a partir das 17h
DAY_START = 6        # a que horas se pode sair de casa (para chegar a outro aeroporto)
EARLY_HOUR = 15      # "cedo" na volta = chegar a casa até às 15h


def split_words(text: str) -> tuple[str, set[str]]:
    """Separa as palavras-chave ('tarde', 'cedo'...) das datas."""
    words, rest = set(), []
    for tok in text.split():
        if tok.lower() in LATE_WORDS | EARLY_WORDS:
            words.add(tok.lower())
        else:
            rest.append(tok)
    return " ".join(rest), words


def parse_span(text: str, today: date | None = None) -> list[str]:
    """'23/04' ou '23/04 a 24/04' -> [início, fim]."""
    parts = [x for x in text.replace(" até ", " a ").split(" a ") if x.strip()]
    days = [parse_day(x, today) for x in parts]
    return [days[0], days[-1]]


MONTH_WORDS = {
    "janeiro": 1, "jan": 1, "january": 1, "fevereiro": 2, "fev": 2, "february": 2, "feb": 2,
    "março": 3, "marco": 3, "march": 3, "abril": 4, "abr": 4, "april": 4, "apr": 4,
    "maio": 5, "mai": 5, "may": 5, "junho": 6, "jun": 6, "june": 6, "julho": 7, "jul": 7, "july": 7,
    "agosto": 8, "ago": 8, "august": 8, "aug": 8, "setembro": 9, "set": 9, "september": 9, "sep": 9,
    "outubro": 10, "out": 10, "october": 10, "oct": 10, "novembro": 11, "nov": 11, "november": 11,
    "dezembro": 12, "dez": 12, "december": 12, "dec": 12,
}
WEEKEND_WORDS = {"fim", "fins", "semana", "fds", "weekend", "weekends"}
MAX_WEEKENDS = 8


def parse_when(text: str, today: date | None = None) -> list[tuple[str, str]]:
    """Fins de semana (sexta -> domingo):
    'fins de semana de novembro', 'novembro 2027', 'próximos 4 fins de semana',
    'este fim de semana'."""
    today = today or date.today()
    words = re.findall(r"[a-zà-ú]+|\d+", text.lower())
    nums = [int(w) for w in words if w.isdigit()]
    month = next((MONTH_WORDS[w] for w in words if w in MONTH_WORDS), None)
    if month:
        year = next((n for n in nums if n > 2000),
                    today.year if month >= today.month else today.year + 1)
        first = date(year, month, 1)
        fridays = [first + timedelta(days=i) for i in range(31)
                   if (first + timedelta(days=i)).month == month and (first + timedelta(days=i)).weekday() == 4]
    elif nums or WEEKEND_WORDS & set(words):
        n = min(nums[0] if nums else 1, MAX_WEEKENDS)
        nxt = today + timedelta(days=(4 - today.weekday()) % 7)
        fridays = [nxt + timedelta(weeks=i) for i in range(n)]
    else:
        raise ValueError("Não percebi o 'quando'. Exemplos: 'fins de semana de novembro', "
                         "'próximos 4 fins de semana', 'este fim de semana'.")
    pairs = [(f.isoformat(), (f + timedelta(days=2)).isoformat()) for f in fridays if f >= today]
    if not pairs:
        raise ValueError("Esses fins de semana já passaram.")
    return pairs[:MAX_WEEKENDS]


HOLIDAY_WORDS = {"feriado", "feriados", "ponte", "pontes", "holiday", "holidays"}
MAX_HOLIDAYS = 8


def easter(year: int) -> date:
    """Domingo de Páscoa (algoritmo anónimo gregoriano)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def pt_holidays(year: int, local: dict | None = None) -> dict[date, str]:
    """Feriados nacionais (+ Carnaval, que quase todos dão) e os locais do config."""
    fixed = {(1, 1): "Ano Novo", (4, 25): "25 de Abril", (5, 1): "1.º de Maio", (6, 10): "Dia de Portugal",
             (8, 15): "Assunção", (10, 5): "5 de Outubro", (11, 1): "Todos os Santos",
             (12, 1): "1.º de Dezembro", (12, 8): "Imaculada Conceição", (12, 25): "Natal"}
    days = {date(year, m, d): name for (m, d), name in fixed.items()}
    e = easter(year)
    days[e - timedelta(days=47)] = "Carnaval"
    days[e - timedelta(days=2)] = "Sexta-feira Santa"
    days[e + timedelta(days=60)] = "Corpo de Deus"
    for md, name in (local or {}).items():
        m, d = (int(x) for x in str(md).split("-"))
        days[date(year, m, d)] = name
    return days


def long_weekends(today: date, local: dict | None = None) -> list[tuple[str, str, str]]:
    """Fins de semana prolongados nos próximos 12 meses: (ida, volta, nome).
    Feriado à segunda: sex -> seg; à sexta: qui -> dom; à terça ou quinta fazem
    ponte (sex -> ter, qua -> dom). À quarta e ao fim de semana não dá jeito."""
    plans = {
        0: (-3, 0, ""), 4: (-1, 2, ""),
        1: (-4, 0, " (ponte na segunda)"), 3: (-1, 3, " (ponte na sexta)"),
    }
    out = []
    for year in (today.year, today.year + 1):
        for day, name in sorted(pt_holidays(year, local).items()):
            if day.weekday() not in plans or day > today + timedelta(days=366):
                continue
            a, b, extra = plans[day.weekday()]
            if day + timedelta(days=a) < today:
                continue
            out.append(((day + timedelta(days=a)).isoformat(), (day + timedelta(days=b)).isoformat(), name + extra))
    seen, unique = set(), []
    for o, r, name in out:
        if (o, r) not in seen:
            seen.add((o, r))
            unique.append((o, r, name))
    return unique


def parse_holidays(text: str, today: date | None = None,
                   local: dict | None = None) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """'feriados', 'próximos 3 feriados', 'pontes de dezembro' -> pares e nomes."""
    today = today or date.today()
    words = re.findall(r"[a-zà-ú]+|\d+", text.lower())
    nums = [int(w) for w in words if w.isdigit()]
    month = next((MONTH_WORDS[w] for w in words if w in MONTH_WORDS), None)
    found = long_weekends(today, local)
    if month:
        found = [x for x in found if int(x[0][5:7]) == month or int(x[1][5:7]) == month]
    found = found[: min(nums[0], MAX_HOLIDAYS) if nums else 4]
    if not found:
        raise ValueError("Não encontrei fins de semana prolongados" + (" nesse mês." if month else "."))
    return [(o, r) for o, r, _ in found], {f"{o}>{r}": name for o, r, name in found}


def is_holiday_text(text: str | None) -> bool:
    return bool(text) and bool(HOLIDAY_WORDS & set(re.findall(r"[a-zà-ú]+", text.lower())))


def parse_bags(bagagem: str | None) -> int:
    """Malas de cabine a incluir no preço (o Google só sabe somar a de cabine)."""
    if not bagagem or str(bagagem).lower() in ("nenhuma", "não", "nao", "no", "false", "0"):
        return 0
    if str(bagagem).lower() in ("cabine", "sim", "yes", "true", "1", "carry-on"):
        return 1
    raise ValueError("bagagem: usa 'cabine' (mala de cabine incluída) ou deixa vazio.")


# cidades mais comuns -> aeroportos (também se pode escrever o código, ex. MAD)
CITY_AIRPORTS = {
    "madrid": ["MAD"], "barcelona": ["BCN"], "sevilha": ["SVQ"], "valencia": ["VLC"], "valência": ["VLC"],
    "malaga": ["AGP"], "málaga": ["AGP"], "palma": ["PMI"], "maiorca": ["PMI"], "ibiza": ["IBZ"],
    "bilbau": ["BIO"], "bilbao": ["BIO"], "tenerife": ["TFS", "TFN"], "lisboa": ["LIS"], "porto": ["OPO"],
    "faro": ["FAO"], "funchal": ["FNC"], "madeira": ["FNC"], "acores": ["PDL"], "açores": ["PDL"],
    "londres": ["LHR", "LGW", "STN", "LTN"], "london": ["LHR", "LGW", "STN", "LTN"],
    "paris": ["CDG", "ORY", "BVA"], "roma": ["FCO", "CIA"], "rome": ["FCO", "CIA"],
    "milao": ["MXP", "LIN", "BGY"], "milão": ["MXP", "LIN", "BGY"], "milan": ["MXP", "LIN", "BGY"],
    "veneza": ["VCE", "TSF"], "napoles": ["NAP"], "nápoles": ["NAP"], "bolonha": ["BLQ"],
    "amesterdao": ["AMS", "EIN"], "amesterdão": ["AMS", "EIN"], "amsterdam": ["AMS", "EIN"],
    "bruxelas": ["BRU", "CRL"], "brussels": ["BRU", "CRL"], "berlim": ["BER"], "berlin": ["BER"],
    "munique": ["MUC"], "frankfurt": ["FRA", "HHN"], "colonia": ["CGN"], "colónia": ["CGN"],
    "dusseldorf": ["DUS", "NRN"], "düsseldorf": ["DUS", "NRN"], "hamburgo": ["HAM"],
    "dublin": ["DUB"], "edimburgo": ["EDI"], "manchester": ["MAN"], "zurique": ["ZRH"],
    "genebra": ["GVA"], "basileia": ["BSL"], "viena": ["VIE"], "praga": ["PRG"], "budapeste": ["BUD"],
    "cracovia": ["KRK"], "cracóvia": ["KRK"], "varsovia": ["WAW", "WMI"], "varsóvia": ["WAW", "WMI"],
    "copenhaga": ["CPH"], "estocolmo": ["ARN"], "oslo": ["OSL"], "helsinquia": ["HEL"],
    "atenas": ["ATH"], "istambul": ["IST", "SAW"], "marraquexe": ["RAK"], "nice": ["NCE"],
    "lyon": ["LYS"], "marselha": ["MRS"], "toulouse": ["TLS"], "bordeus": ["BOD"], "nantes": ["NTE"],
    "luxemburgo": ["LUX"], "malta": ["MLA"],
    # longo curso
    "nova iorque": ["JFK", "EWR"], "new york": ["JFK", "EWR"], "boston": ["BOS"], "miami": ["MIA"],
    "orlando": ["MCO"], "chicago": ["ORD"], "las vegas": ["LAS"], "los angeles": ["LAX"],
    "san francisco": ["SFO"], "toronto": ["YYZ"], "montreal": ["YUL"], "cancun": ["CUN"],
    "são paulo": ["GRU"], "sao paulo": ["GRU"], "rio de janeiro": ["GIG"], "dubai": ["DXB"],
}


# países -> aeroportos principais (os mais servidos a partir do Porto primeiro)
COUNTRY_AIRPORTS = {
    "holanda": ["AMS", "EIN", "RTM"], "países baixos": ["AMS", "EIN", "RTM"],
    "paises baixos": ["AMS", "EIN", "RTM"], "netherlands": ["AMS", "EIN", "RTM"],
    "espanha": ["MAD", "BCN", "AGP", "SVQ", "VLC", "PMI", "ALC", "BIO"],
    "spain": ["MAD", "BCN", "AGP", "SVQ", "VLC", "PMI", "ALC", "BIO"],
    "itália": ["FCO", "CIA", "MXP", "BGY", "VCE", "NAP", "BLQ", "PSA"],
    "italia": ["FCO", "CIA", "MXP", "BGY", "VCE", "NAP", "BLQ", "PSA"],
    "italy": ["FCO", "CIA", "MXP", "BGY", "VCE", "NAP", "BLQ", "PSA"],
    "frança": ["CDG", "ORY", "BVA", "LYS", "NCE", "MRS", "TLS", "BOD", "NTE"],
    "franca": ["CDG", "ORY", "BVA", "LYS", "NCE", "MRS", "TLS", "BOD", "NTE"],
    "france": ["CDG", "ORY", "BVA", "LYS", "NCE", "MRS", "TLS", "BOD", "NTE"],
    "reino unido": ["LHR", "LGW", "STN", "LTN", "MAN", "EDI", "BRS", "LPL"],
    "inglaterra": ["LHR", "LGW", "STN", "LTN", "MAN", "BRS", "LPL"],
    "uk": ["LHR", "LGW", "STN", "LTN", "MAN", "EDI", "BRS", "LPL"],
    "escócia": ["EDI", "GLA"], "escocia": ["EDI", "GLA"],
    "alemanha": ["BER", "MUC", "FRA", "DUS", "CGN", "HAM", "NRN", "STR"],
    "germany": ["BER", "MUC", "FRA", "DUS", "CGN", "HAM", "NRN", "STR"],
    "bélgica": ["BRU", "CRL"], "belgica": ["BRU", "CRL"], "belgium": ["BRU", "CRL"],
    "suíça": ["GVA", "ZRH", "BSL"], "suica": ["GVA", "ZRH", "BSL"], "switzerland": ["GVA", "ZRH", "BSL"],
    "irlanda": ["DUB"], "ireland": ["DUB"],
    "portugal": ["LIS", "FAO", "FNC", "PDL"],
    "polónia": ["KRK", "WAW", "WMI", "GDN", "WRO"], "polonia": ["KRK", "WAW", "WMI", "GDN", "WRO"],
    "grécia": ["ATH", "SKG"], "grecia": ["ATH", "SKG"], "greece": ["ATH", "SKG"],
    "áustria": ["VIE", "SZG"], "austria": ["VIE", "SZG"],
    "chéquia": ["PRG"], "chequia": ["PRG"], "república checa": ["PRG"], "republica checa": ["PRG"],
    "hungria": ["BUD"], "dinamarca": ["CPH", "BLL"], "suécia": ["ARN", "GOT"], "suecia": ["ARN", "GOT"],
    "noruega": ["OSL"], "croácia": ["ZAG", "SPU", "DBV"], "croacia": ["ZAG", "SPU", "DBV"],
    "marrocos": ["RAK", "CMN", "FEZ", "TNG"], "luxemburgo": ["LUX"], "malta": ["MLA"],
}


def resolve_airports(text: str) -> list[str]:
    """'Madrid' -> ['MAD'], 'MAD' -> ['MAD'], 'MAD,BCN' -> ['MAD', 'BCN'],
    'Holanda' -> todos os aeroportos principais do país, 'Las Vegas' -> ['LAS']."""
    codes: list[str] = []
    for chunk in text.split(","):
        key = " ".join(chunk.lower().split())
        if key in COUNTRY_AIRPORTS or key in CITY_AIRPORTS:
            codes += COUNTRY_AIRPORTS.get(key) or CITY_AIRPORTS[key]
            continue
        for part in chunk.replace("/", " ").split():
            if part.lower() in COUNTRY_AIRPORTS:
                codes += COUNTRY_AIRPORTS[part.lower()]
            elif part.lower() in CITY_AIRPORTS:
                codes += CITY_AIRPORTS[part.lower()]
            elif len(part) == 3 and part.isalpha():
                codes.append(part.upper())
            else:
                raise ValueError(f"Não conheço '{part}'. Usa uma cidade, um país ou o código do "
                                 "aeroporto (ex. Madrid, Holanda, MAD).")
    if not codes:
        raise ValueError("Falta o destino.")
    return list(dict.fromkeys(codes))


def is_country(destino: str | None) -> bool:
    return bool(destino) and " ".join(destino.lower().split()) in COUNTRY_AIRPORTS


def apply_request(cfg: dict, ida: str | None, volta: str | None, top: int | None, hora: int | None,
                  destino: str | None = None, chegar_ate: int | None = None,
                  origem: str | None = None, today: date | None = None,
                  quando: str | None = None, bagagem: str | None = None,
                  pessoas: int | None = None) -> dict:
    """Config para um pedido à medida: só essas datas, top N, e opcionalmente
    outro destino/origem, hora mínima de partida na ida e hora máxima de
    chegada a casa na volta. 'tarde' na ida e 'cedo' na volta também valem.

    Com `quando` (ex. 'fins de semana de novembro') testa cada fim de semana,
    sexta a partir das 17h (ou `hora`) -> domingo, e mostra o melhor de cada."""
    if quando:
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
    return new


def _hour_rule(cfg: dict, name: str, day: str) -> int | None:
    rules = {str(k): v for k, v in (cfg["dates"].get(name) or {}).items()}
    return None if rules.get(day) is None else int(rules[day])


def earliest_hour(cfg: dict, day: str) -> int:
    """Hora mínima de partida na ida para esse dia (0 = qualquer hora)."""
    return _hour_rule(cfg, "earliest_departure", day) or 0


def latest_arrival(cfg: dict, day: str) -> int | None:
    """Hora máxima de chegada a casa na volta para esse dia (None = qualquer)."""
    return _hour_rule(cfg, "latest_arrival", day)


def ground_cost(cfg: dict, airport: str) -> float:
    return float(cfg["airports"][airport].get("ground_cost", 0))


def build_trips(legs: list[Leg], cfg: dict, per_pair: int = 1) -> list[Trip]:
    """As `per_pair` viagens mais baratas (voos + comboio) para cada par de
    datas válido, todas juntas e ordenadas por preço.

    A ida e a volta são escolhidas de forma independente, por isso podem ser
    de aeroportos e companhias diferentes. Um bilhete de ida e volta na mesma
    companhia ganha se custar o mesmo ou menos.
    """
    origins = origin_codes(cfg)
    outs: dict[str, list[Leg]] = {}
    rets: dict[str, list[Leg]] = {}
    rts: dict[tuple[str, str], list[Leg]] = {}
    for leg in legs:
        if leg.ret_day:
            rts.setdefault((leg.day, leg.ret_day), []).append(leg)
        elif leg.frm in origins:
            outs.setdefault(leg.day, []).append(leg)
        else:
            rets.setdefault(leg.day, []).append(leg)

    trips = []
    for o, r in date_pairs(cfg):
        options = []
        for rt in rts.get((o, r), []):
            g = ground_cost(cfg, rt.to)
            options.append(Trip(rt, None, g, g))
        for out, ret in itertools.product(outs.get(o, []), rets.get(r, [])):
            options.append(Trip(out, ret, ground_cost(cfg, out.to), ground_cost(cfg, ret.frm),
                                home_cost(cfg, out.frm), home_cost(cfg, ret.to)))
        # sort estável: em caso de empate fica o de ida e volta (vem primeiro)
        trips += sorted(options, key=lambda t: t.total)[:per_pair]
    return sorted(trips, key=lambda t: t.total)


# ---------------------------------------------------------------- fornecedor
# Cookie de "rejeitar tudo". Sem ele, pedidos vindos da UE recebem a página de
# consentimento ("Antes de continuar") em vez dos resultados.
GOOGLE_CONSENT_COOKIES = {"SOCS": "CAESEwgDEgk0ODE3Nzk3MjQaAmVuIAEaBgiA_LyaBg"}


def _consent_fetcher():
    from fast_flights.integrations.base import FetchIntegration
    from primp import Client

    class ConsentFetcher(FetchIntegration):
        def fetch_html(self, q, /) -> str:
            client = Client(impersonate="chrome_145", impersonate_os="macos",
                            referer=True, cookie_store=True)
            params = q.params() if hasattr(q, "params") else {"q": q}
            return client.get("https://www.google.com/travel/flights", params=params,
                              cookies=GOOGLE_CONSENT_COOKIES).text

    return ConsentFetcher()


def parse_flights(html: str):
    """Como o `fast_flights.parser.parse`, mas lê as duas listas do Google.

    A página traz os "melhores voos" (payload[2]) e os "outros voos"
    (payload[3]); o fast-flights 3.1 só lê a segunda e perdia, por exemplo, o
    direto da Transavia OPO-AMS que o Google mostra no topo. Juntamos as duas
    antes de usar o parser da biblioteca.
    """
    from fast_flights.parser import parse_js
    from selectolax.lexbor import LexborHTMLParser

    script = LexborHTMLParser(html).css_first(r"script.ds\:1")
    if script is None:
        raise RuntimeError("a página não tem resultados (bloqueio ou página de consentimento?)")
    js = script.text()
    head, rest = js.split("data:", 1)
    data, tail = rest.rsplit(",", 1)
    try:
        payload = json.loads(data)
        best = (payload[2] or [None])[0] or []
        other = (payload[3] or [None])[0] or []
    except (ValueError, IndexError, TypeError):
        return parse_js(js)       # formato inesperado: deixa o parser original decidir
    if not best:
        return parse_js(js)
    if payload[3]:
        payload[3][0] = best + other
    else:
        payload[3] = [best + other]
    return parse_js(f"{head}data:{json.dumps(payload)},{tail}")


def fetch_cheapest(frm: str, to: str, day: str, ret: str | None, cfg: dict) -> list[Leg]:
    """Pesquisa no Google Flights (via fast-flights) e devolve os voos mais
    baratos (`search.options_per_search`, por defeito só 1): só ida, ou ida e
    volta se `ret` estiver preenchido.

    Para trocar de fornecedor (ex.: SerpApi), basta substituir esta função por
    outra que devolva um Leg ou None. O resto do código não muda.
    """
    from fast_flights import FlightQuery, FlightsNotFound, Passengers, create_query

    s = cfg["search"]
    adults = max(1, int(s.get("passengers", 1)))
    flights = [FlightQuery(date=day, from_airport=frm, to_airport=to, max_stops=s.get("max_stops"))]
    if ret:
        flights.append(FlightQuery(date=ret, from_airport=to, to_airport=frm, max_stops=s.get("max_stops")))
    q = create_query(
        flights=flights,
        trip="round-trip" if ret else "one-way",
        seat="economy",
        # pesquisa para todos: se só houver 1 lugar àquele preço, o total sobe e vê-se
        passengers=Passengers(adults=adults),
        currency=s["currency"],
        language="pt-PT",
        carry_on_bags=s.get("carry_on_bags", 0),
        checked_bags=s.get("checked_bags", 0),
    )
    try:
        results = parse_flights(_consent_fetcher().fetch_html(q))
    except FlightsNotFound:
        return []
    except (TypeError, IndexError):
        # o parser rebenta assim quando a página vem sem voos (ex.: a Ryanair
        # não voa nesse dia, ou não há rota). Um bloqueio do Google dá outro erro e é contado.
        return []

    priced = [f for f in results if getattr(f, "price", 0) and f.price > 0]
    origins = origin_codes(cfg)
    # de outro aeroporto (ex. Lisboa) é preciso lá chegar: o dia em casa começa às
    # DAY_START e acaba às 24h, e somam-se/tiram-se as `lead_hours` dessa origem
    if frm in origins:
        lead = origin_info(cfg, frm).get("lead_hours", 0)
        min_hour = max(earliest_hour(cfg, day), DAY_START) + lead if lead else earliest_hour(cfg, day)
        if min_hour:
            priced = [f for f in priced if f.flights and f.flights[0].departure.time[0] >= min_hour]
    else:
        lead = origin_info(cfg, to).get("lead_hours", 0)
        max_hour = latest_arrival(cfg, day)
        if lead:
            max_hour = (24 if max_hour is None else max_hour) - lead
        if max_hour is not None:
            priced = [f for f in priced if f.flights and arrives_by(f.flights[-1].arrival, day, max_hour)]
    legs: list[Leg] = []
    for f in sorted(priced, key=lambda f: f.price):
        leg = Leg(
            frm=frm, to=to, day=day,
            price=round(float(f.price) / adults, 2),   # o Google dá o total para todos
            airlines=", ".join(f.airlines),
            stops=max(len(f.flights) - 1, 0),
            currency=s["currency"],
            ret_day=ret,
            adults=adults,
            depart="%02d:%02d" % tuple(f.flights[0].departure.time) if f.flights else "",
            arrive="" if ret or not f.flights else format_arrival(f.flights[-1].arrival, day),
        )
        if leg not in legs:          # o Google às vezes repete o mesmo voo
            legs.append(leg)
        if len(legs) >= s.get("options_per_search", 1):
            break
    return legs


def format_arrival(arrival, day: str) -> str:
    """'13:30', ou '08:10 (+1 dia)' se só chega no dia seguinte."""
    hhmm = "%02d:%02d" % tuple(arrival.time)
    extra = (date(*arrival.date) - date.fromisoformat(day)).days
    return f"{hhmm} (+{extra} dia{'s' if extra > 1 else ''})" if extra > 0 else hhmm


def arrives_by(arrival, day: str, max_hour: int) -> bool:
    """Chega no próprio dia até às `max_hour`:00?"""
    y, m, d = arrival.date
    h, mi = arrival.time
    return date(y, m, d).isoformat() == day and (h, mi) <= (max_hour, 0)


# ---------------------------------------------------------------- estado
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


# ---------------------------------------------------------------- mensagens
WEEKDAYS_PT = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]


def fmt_day(d: str, weekday: bool = True) -> str:
    """'2027-04-23' -> 'sex 23 abr' (ou '23 abr' sem o dia da semana)."""
    x = date.fromisoformat(d)
    day = f"{x.day} {MONTHS_PT[x.month - 1]}"
    return f"{WEEKDAYS_PT[x.weekday()]} {day}" if weekday else day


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


# aeroporto -> cidade para procurar alojamento (nomes que o Booking/Airbnb percebem)
AIRPORT_CITY = {
    "MAD": "Madrid", "BCN": "Barcelona", "SVQ": "Sevilla", "VLC": "Valencia", "AGP": "Malaga",
    "PMI": "Palma de Mallorca", "IBZ": "Ibiza", "ALC": "Alicante", "BIO": "Bilbao", "TFS": "Tenerife",
    "TFN": "Tenerife", "LIS": "Lisboa", "OPO": "Porto", "FAO": "Faro", "FNC": "Funchal",
    "PDL": "Ponta Delgada", "LHR": "London", "LGW": "London", "STN": "London", "LTN": "London",
    "MAN": "Manchester", "EDI": "Edinburgh", "GLA": "Glasgow", "BRS": "Bristol", "LPL": "Liverpool",
    "CDG": "Paris", "ORY": "Paris", "BVA": "Paris", "LYS": "Lyon", "NCE": "Nice", "MRS": "Marseille",
    "TLS": "Toulouse", "BOD": "Bordeaux", "NTE": "Nantes", "FCO": "Rome", "CIA": "Rome",
    "MXP": "Milan", "LIN": "Milan", "BGY": "Milan", "VCE": "Venice", "TSF": "Venice", "NAP": "Naples",
    "BLQ": "Bologna", "PSA": "Pisa", "AMS": "Amsterdam", "EIN": "Eindhoven", "RTM": "Rotterdam",
    "BRU": "Brussels", "CRL": "Brussels", "BER": "Berlin", "MUC": "Munich", "FRA": "Frankfurt",
    "HHN": "Frankfurt", "DUS": "Dusseldorf", "NRN": "Dusseldorf", "CGN": "Cologne", "HAM": "Hamburg",
    "STR": "Stuttgart", "DUB": "Dublin", "ZRH": "Zurich", "GVA": "Geneva", "BSL": "Basel",
    "VIE": "Vienna", "SZG": "Salzburg", "PRG": "Prague", "BUD": "Budapest", "KRK": "Krakow",
    "WAW": "Warsaw", "WMI": "Warsaw", "GDN": "Gdansk", "WRO": "Wroclaw", "CPH": "Copenhagen",
    "BLL": "Billund", "ARN": "Stockholm", "GOT": "Gothenburg", "OSL": "Oslo", "HEL": "Helsinki",
    "ATH": "Athens", "SKG": "Thessaloniki", "IST": "Istanbul", "SAW": "Istanbul", "ZAG": "Zagreb",
    "SPU": "Split", "DBV": "Dubrovnik", "RAK": "Marrakech", "CMN": "Casablanca", "FEZ": "Fes",
    "TNG": "Tangier", "LUX": "Luxembourg", "MLA": "Malta",
}


def stay_links(trip: Trip, cfg: dict) -> dict | None:
    """Campo '🏨 Alojamento em Amsterdam' com os links do Booking e do Airbnb já
    com as datas da viagem (None se não se souber a cidade)."""
    city = cfg.get("stay_city") or AIRPORT_CITY.get(trip.out.to)
    if not city:
        return None
    n, q = cfg["search"]["passengers"], quote(city)
    ci, co = trip.out.day, trip.ret_day
    booking = (f"https://www.booking.com/searchresults.pt-pt.html?ss={q}&checkin={ci}&checkout={co}"
               f"&group_adults={n}&no_rooms=1")
    airbnb = f"https://www.airbnb.pt/s/{q}/homes?checkin={ci}&checkout={co}&adults={n}"
    return {"name": f"🏨 Alojamento em {city}", "value": f"[Booking]({booking}) · [Airbnb]({airbnb})",
            "inline": False}


def trip_embed(trip: Trip, cfg: dict, rank: int | None = None, color: int = BLUE) -> dict:
    """Uma viagem como cartão do Discord: preço e datas no título, ida e volta
    lado a lado, alojamento por baixo e o transporte em terra no rodapé."""
    n = cfg["search"]["passengers"]
    cur = trip.out.currency
    num = f"{rank}. " if rank else ""
    title = f"✈️ {num}{money(trip.total, cur)}/pessoa · {fmt_day(trip.out.day)} → {fmt_day(trip.ret_day)}"
    nights = f"{trip.nights} noite" + ("s" if trip.nights != 1 else "")
    desc = f"{nights} · ≈ **{money(trip.total * n, cur)}** para {n}" if n > 1 else nights
    label = (cfg["dates"].get("labels") or {}).get(trip.key)
    if label:
        desc += f" · 🎉 {label}"
    if trip.ret is None:
        legs = [leg_field("Ida e volta", trip.out, trip.ground_out, cfg)]
    else:
        legs = [leg_field("Ida", trip.out, trip.ground_out, cfg, trip.home_out),
                leg_field("Volta", trip.ret, trip.ground_ret, cfg, trip.home_ret)]
    fields = [f for f, _ in legs]
    stay = stay_links(trip, cfg)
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


# ---------------------------------------------------------------- execução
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
    top = trips[: cfg["alerts"]["summary_top_n"]]
    extra = " (voos + comboio, por pessoa)" if any(ground_cost(cfg, a) for a in cfg["airports"]) \
        else " (por pessoa)"
    body = f"🔎 **Pedido: {request}**{extra}\n"
    body += "👀 Carrega num botão para vigiar essas datas e seres avisado quando baixar." if top \
        else "Não encontrei voos para essas datas."
    embeds = [trip_embed(t, cfg, rank=i, color=GREEN if i == 1 else BLUE) for i, t in enumerate(top, 1)]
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


def search_all(cfg: dict, fetch=fetch_cheapest, sleep=time.sleep,
               errors: list | None = None) -> tuple[list[Leg], bool]:
    """Corre todas as pesquisas do cfg. Devolve (voos, todas_falharam).
    Com `search.workers` > 1 faz várias ao mesmo tempo (o /explorar usa isto)."""
    searches = build_searches(cfg)
    workers = max(1, int(cfg["search"].get("workers", 1)))
    print(f"{len(searches)} pesquisas a fazer" + (f" ({workers} em paralelo)" if workers > 1 else ""))

    def one(search):
        """Lista de voos, ou None se a pesquisa falhou (sem voos = lista vazia)."""
        frm, to, day, ret = search
        try:
            found = fetch(frm, to, day, ret, cfg)
            found = found if isinstance(found, list) else [found] if found else []
        except Exception as e:  # noqa: BLE001 - não queremos parar tudo por uma pesquisa
            print(f"  ! {frm}-{to} {day}{'->' + ret if ret else ''}: {type(e).__name__}: {str(e)[:120]}")
            if errors is not None:
                errors.append(f"{type(e).__name__}: {str(e)[:150]}")
            found = None
        sleep(cfg["search"]["delay_seconds"])
        return found

    if workers > 1:
        with ThreadPoolExecutor(workers) as pool:
            results = list(pool.map(one, searches))
    else:
        results = [one(s) for s in searches]
    legs: list[Leg] = []
    for found in results:
        for leg in found or []:
            legs.append(leg)
            print(f"  {leg.key}: {leg.price:.0f} {leg.currency} ({leg.airlines})")
    failures = sum(1 for r in results if r is None)
    return legs, bool(searches) and failures == len(searches)


# ---------------------------------------------------------------- histórico (gráfico)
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


# ---------------------------------------------------------------- compra já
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


# ---------------------------------------------------------------- vigilâncias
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
                   "passengers": w.get("passengers", cfg["search"]["passengers"])},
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
        msgs.append((f"🔔 {who}**Vigilância #{w['id']}** ({w['label']}): abaixo de {w['max']} €/pessoa!",
                     [trip_embed(t, wc, color=GREEN) for t in under[:3]]))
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
    return head, [trip_embed(t, wc, rank=i, color=GREEN if w.get("max") and t.total <= w["max"] else BLUE)
                  for i, t in enumerate(trips[: cfg["alerts"]["summary_top_n"]], 1)]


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
                           bagagem=req.get("bagagem"), pessoas=num("pessoas"))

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
                embeds = [trip_embed(best, watch_cfg(cfg, w), color=color)]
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
               "chegar_ate": args.chegar_ate, "quando": args.quando, "bagagem": args.bagagem}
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
