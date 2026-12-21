"""Voos: o que pesquisar, a pesquisa no Google Flights e as combinações de
ida e volta (incluindo outros aeroportos de partida e o comboio até ao destino)."""
from __future__ import annotations

import itertools
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date

from datas import DAY_START, daterange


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


def best_per_departure(trips: list[Trip]) -> list[Trip]:
    """Nas datas flexíveis: a melhor viagem de cada dia de ida (senão o top 5
    eram 5 variações da mesma ida, só a mudar o dia da volta)."""
    seen: set[str] = set()
    out = []
    for t in trips:
        if t.out.day not in seen:
            seen.add(t.out.day)
            out.append(t)
    return out
