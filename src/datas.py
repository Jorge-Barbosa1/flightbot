"""Datas: dias escritos à portuguesa, fins de semana, feriados e pontes."""
from __future__ import annotations

import re
from datetime import date, timedelta


MONTHS_PT = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def daterange(start: str, end: str) -> list[str]:
    d0, d1 = date.fromisoformat(str(start)), date.fromisoformat(str(end))
    return [(d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)]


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


WEEKDAYS_PT = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]


def fmt_day(d: str, weekday: bool = True) -> str:
    """'2027-04-23' -> 'sex 23 abr' (ou '23 abr' sem o dia da semana)."""
    x = date.fromisoformat(d)
    day = f"{x.day} {MONTHS_PT[x.month - 1]}"
    return f"{WEEKDAYS_PT[x.weekday()]} {day}" if weekday else day


# datas flexíveis: "entre 20/04 e 30/04" ou um mês inteiro, com N noites
FLEX_NIGHTS = (2, 7)      # por defeito, se não disserem quantas noites
MAX_FLEX_DAYS = 45        # janela máxima (cada dia são 2 pesquisas por aeroporto)
DATE_RE = r"\d{1,2}/\d{1,2}(?:/\d{2,4})?"


def parse_nights(text: str | int | None) -> tuple[int, int]:
    """'3' -> (3, 3); '3-5', '3 a 5', '3 a 5 noites' -> (3, 5)."""
    if text in (None, ""):
        return FLEX_NIGHTS
    nums = [int(n) for n in re.findall(r"\d+", str(text))]
    if not nums or len(nums) > 2:
        raise ValueError("noites: escreve um número (ex. 4) ou um intervalo (ex. 3-5).")
    lo, hi = min(nums), max(nums)
    if not 1 <= lo <= hi <= 30:
        raise ValueError("noites: entre 1 e 30.")
    return lo, hi


def parse_window(text: str, today: date | None = None) -> tuple[str, str] | None:
    """'entre 20/04 e 30/04', 'de 20/04 a 30/04', '20/04-30/04' -> (início, fim).
    None se o texto não tiver duas datas."""
    found = re.findall(DATE_RE, text)
    if len(found) != 2:
        return None
    a = parse_day(found[0], today)
    b = parse_day(found[1], date.fromisoformat(a))          # o fim conta a partir do início
    return a, b


def month_window(text: str, today: date | None = None) -> tuple[str, str] | None:
    """'maio', 'maio 2027' -> (1 de maio ou hoje, 31 de maio). None sem mês."""
    today = today or date.today()
    words = re.findall(r"[a-zà-ú]+|\d+", text.lower())
    month = next((MONTH_WORDS[w] for w in words if w in MONTH_WORDS), None)
    if not month or WEEKEND_WORDS & set(words) or HOLIDAY_WORDS & set(words):
        return None
    year = next((int(w) for w in words if w.isdigit() and int(w) > 2000),
                today.year if month >= today.month else today.year + 1)
    first = date(year, month, 1)
    last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return max(first, today).isoformat(), last.isoformat()
