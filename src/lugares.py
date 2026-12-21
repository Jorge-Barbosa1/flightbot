"""Cidades e países -> aeroportos, e aeroporto -> cidade (para o alojamento)."""
from __future__ import annotations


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
