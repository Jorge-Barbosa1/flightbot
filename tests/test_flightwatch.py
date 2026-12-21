import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import alojamento  # noqa: E402
import datas  # noqa: E402
import flightwatch as fw  # noqa: E402
import mensagens  # noqa: E402
import voos  # noqa: E402


@pytest.fixture
def cfg():
    return {
        "origin": "OPO",
        "airports": {"AMS": {"name": "Amesterdão", "ground_cost": 0},
                     "NRN": {"name": "Weeze", "ground_cost": 30, "ground_time": "~2h30"}},
        "dates": {"outbound": ["2027-04-25", "2027-04-26"], "return": ["2027-04-28", "2027-04-29"],
                  "min_nights": 2, "max_nights": 4},
        "search": {"passengers": 2, "currency": "EUR", "max_stops": 1,
                   "carry_on_bags": 0, "checked_bags": 0, "delay_seconds": 0},
        "alerts": {"max_price_per_person": 180, "min_drop_to_realert": 5, "summary_top_n": 2},
        "max_queries_per_run": 60,
    }


@pytest.fixture(autouse=True)
def no_urls(monkeypatch):
    monkeypatch.setattr(fw.Leg, "google_flights_url", lambda self: "http://example/x")


def leg(frm, to, day, price, airline="Ryanair", ret=None):
    return fw.Leg(frm, to, day, price, airline, 0, "EUR", ret)


def alert_text(trip, cfg):
    return mensagens.embed_text(fw.trip_embed(trip, cfg))


def capture(sent):
    """Finge o send_discord: guarda o texto da mensagem e o dos cartões."""
    def fake(text, dry=False, rows=None, embeds=None):
        sent.append("\n".join([text] + [mensagens.embed_text(e) for e in embeds or []]))
    return fake


def fake_fetch(prices):
    """prices: {(de, para): preço}; o mesmo preço para todos os dias."""
    def fetch(frm, to, day, ret, cfg):
        p = prices.get((frm, to, "rt") if ret else (frm, to))
        return leg(frm, to, day, p, ret=ret) if p is not None else None
    return fetch


def test_fmt_day_has_weekday():
    assert fw.fmt_day("2027-04-23") == "sex 23 abr"
    assert fw.fmt_day("2027-05-01") == "sáb 1 mai"
    assert fw.fmt_day("2027-05-01", weekday=False) == "1 mai"


def test_daterange_inclusive():
    assert fw.daterange("2027-04-26", "2027-04-28") == ["2027-04-26", "2027-04-27", "2027-04-28"]


def test_date_pairs_respect_nights(cfg):
    # 25->28:3, 25->29:4, 26->28:2, 26->29:3
    assert len(fw.date_pairs(cfg)) == 4
    cfg["dates"]["min_nights"] = 3
    assert fw.date_pairs(cfg) == [("2027-04-25", "2027-04-28"), ("2027-04-25", "2027-04-29"),
                                  ("2027-04-26", "2027-04-29")]


def test_searches_are_one_way_both_directions(cfg):
    s = voos.build_searches(cfg)
    # 2 dias de ida x 2 aeroportos + 2 dias de volta x 2 aeroportos
    assert len(s) == 8
    assert ("OPO", "NRN", "2027-04-25", None) in s and ("AMS", "OPO", "2027-04-29", None) in s
    cfg["roundtrip_airports"] = ["AMS"]
    s = voos.build_searches(cfg)
    assert len(s) == 8 + 4                                    # + 1 ida e volta por par de datas
    assert ("OPO", "AMS", "2027-04-25", "2027-04-28") in s
    cfg["max_queries_per_run"] = 3
    assert len(voos.build_searches(cfg)) == 3


def test_trips_mix_airports_and_add_ground_cost(cfg):
    legs = [
        leg("OPO", "AMS", "2027-04-25", 100),
        leg("OPO", "NRN", "2027-04-25", 60),      # 60 + 30 comboio = 90 < 100
        leg("AMS", "OPO", "2027-04-28", 70),      # 70 < 50 + 30
        leg("NRN", "OPO", "2027-04-28", 50),
    ]
    trips = fw.build_trips(legs, cfg)
    assert len(trips) == 1                        # só 25->28 tem ida e volta
    t = trips[0]
    assert (t.out.to, t.ret.frm) == ("NRN", "AMS")
    assert t.total == 60 + 30 + 70
    assert t.nights == 3


def test_roundtrip_wins_when_cheaper_or_equal(cfg):
    one_way = [leg("OPO", "AMS", "2027-04-25", 100), leg("AMS", "OPO", "2027-04-28", 80)]
    rt = leg("OPO", "AMS", "2027-04-25", 180, "KLM", ret="2027-04-28")
    t = fw.build_trips(one_way + [rt], cfg)[0]
    assert t.ret is None and t.total == 180 and t.ret_day == "2027-04-28"   # empate: ida e volta
    pricier_rt = leg("OPO", "AMS", "2027-04-25", 181, "KLM", ret="2027-04-28")
    t = fw.build_trips(one_way + [pricier_rt], cfg)[0]
    assert t.ret is not None and t.total == 180


def test_roundtrip_ground_cost_counts_both_ways(cfg):
    rt = leg("OPO", "NRN", "2027-04-25", 100, ret="2027-04-28")
    t = fw.build_trips([rt], cfg)[0]
    assert t.total == 100 + 2 * 30
    msg = alert_text(t, cfg)
    assert "Ida e volta" in msg and "OPO ⇄ NRN" in msg and "cada sentido" in msg


def test_format_alert_shows_both_legs_and_train(cfg):
    t = fw.Trip(leg("OPO", "NRN", "2027-04-25", 60), leg("AMS", "OPO", "2027-04-28", 70, "Vueling"), 30, 0)
    msg = alert_text(t, cfg)
    assert "dom 25 abr → qua 28 abr" in msg and "3 noites" in msg
    assert "160 €/pessoa" in msg and "320 €** para 2" in msg
    assert "+30 € comboio/autocarro" in msg and "Weeze (NRN): ~2h30" in msg
    assert msg.count("comboio") == 1                          # volta é de AMS, sem comboio


def test_health_alert_after_two_bad_runs_and_recovery(cfg, tmp_path, discord):
    paths = watch_paths(tmp_path)
    add_watch(cfg, paths, user="42")
    discord.clear()

    def boom(*a, **k):
        raise RuntimeError("bloqueado")

    run = lambda fetch: fw.run_watches(cfg, fetch=fetch, sleep=lambda s: None, today=TODAY, **paths)  # noqa: E731
    assert run(boom) == 0                                                # não rebenta
    assert discord == []                                                 # 1 falha: ainda não avisa
    run(boom)
    assert len(discord) == 1 and "não está a conseguir pesquisar" in discord[0] and "bloqueado" in discord[0]
    run(boom)
    assert len(discord) == 1                                             # não repete
    run(fake_fetch({("OPO", "MAD"): 300, ("MAD", "OPO"): 300}))
    assert "voltou a conseguir" in discord[-1]


def test_request_when_google_blocks(cfg, tmp_path, discord):
    def boom(*a, **k):
        raise RuntimeError("bloqueado")

    fw.handle_pedido(cfg, {"acao": "flight", "destino": "MAD", "ida": "20/11", "volta": "22/11"},
                     fetch=boom, sleep=lambda s: None, today=TODAY, **watch_paths(tmp_path))
    assert "Não consegui pesquisar" in discord[-1]


def test_old_state_keys_are_dropped(tmp_path):
    p = tmp_path / "s.json"
    p.write_text('{"OPO-AMS|2027-04-24|2027-04-28": {"last_seen": 1}, '
                 '"2027-04-24>2027-04-28": {"last_seen": 2}}', encoding="utf-8")
    assert list(fw.load_state(p)) == ["2027-04-24>2027-04-28"]


def test_real_config_loads_and_builds():
    cfg = fw.load_config()
    r = fw.apply_request(cfg, "20/11", "22/11", None, None, destino="Madrid", today=TODAY)
    assert voos.build_searches(r)
    with pytest.raises(ValueError):                           # já não há destino por defeito
        fw.apply_request(cfg, "20/11", "22/11", None, None, today=TODAY)


def test_split_message_never_cuts_a_trip():
    trips = [f"✈️ viagem {i}\n" + "x" * 500 for i in range(5)]
    chunks = mensagens.split_message("📊 Resumo\n\n" + "\n\n".join(trips))
    assert all(len(c) <= 1900 for c in chunks)
    assert len(chunks) > 1
    for t in trips:                                           # cada viagem inteira numa só mensagem
        assert sum(t in c for c in chunks) == 1
    assert mensagens.split_message("y" * 4000) == ["y" * 1900, "y" * 1900, "y" * 200]


TODAY = __import__("datetime").date(2026, 10, 20)


def test_parse_dates():
    assert datas.parse_day("23/04", TODAY) == "2027-04-23"          # próxima ocorrência
    assert datas.parse_day("23/10", TODAY) == "2026-10-23"
    assert datas.parse_day("1/5/27") == "2027-05-01"
    assert datas.parse_day("2027-04-23") == "2027-04-23"
    assert fw.parse_span("23/04", TODAY) == ["2027-04-23", "2027-04-23"]
    assert fw.parse_span("23/04 a 24/04", TODAY) == ["2027-04-23", "2027-04-24"]


def test_apply_request(cfg):
    r = fw.apply_request(cfg, "23/04", "01/05", 3, 17, today=TODAY)
    assert fw.date_pairs(r) == [("2027-04-23", "2027-05-01")]
    assert voos.earliest_hour(r, "2027-04-23") == 17 and voos.earliest_hour(r, "2027-04-24") == 0
    assert r["alerts"]["summary_top_n"] == 3
    assert cfg["dates"]["outbound"] == ["2027-04-25", "2027-04-26"]   # o original não muda


def test_request_other_destination_with_words(cfg):
    r = fw.apply_request(cfg, "tarde 23/10/2026", "early 25/10/2026", 3, None, destino="Madrid")
    assert r["airports"] == {"MAD": {"name": "MAD", "ground_cost": 0}}
    assert fw.date_pairs(r) == [("2026-10-23", "2026-10-25")]
    assert voos.earliest_hour(r, "2026-10-23") == fw.LATE_HOUR
    assert voos.latest_arrival(r, "2026-10-25") == fw.EARLY_HOUR
    assert r["roundtrip_airports"] == []          # com hora de chegada não dá para usar ida e volta
    assert [s[:2] for s in voos.build_searches(r)] == [("OPO", "MAD"), ("MAD", "OPO")]


def test_resolve_airports():
    assert fw.resolve_airports("Londres") == ["LHR", "LGW", "STN", "LTN"]
    assert fw.resolve_airports("mad, bcn") == ["MAD", "BCN"]
    with pytest.raises(ValueError):
        fw.resolve_airports("Atlântida")


def test_bad_request_dates(cfg):
    with pytest.raises(ValueError):
        fw.apply_request(cfg, "25/10/2026", "23/10/2026", 3, None, destino="MAD")


def test_arrives_by():
    class A:
        date, time = (2026, 10, 25), (14, 59)
    assert voos.arrives_by(A, "2026-10-25", 15)
    A.time = (15, 1)
    assert not voos.arrives_by(A, "2026-10-25", 15)
    A.date, A.time = (2026, 10, 26), (8, 0)                          # chega no dia seguinte
    assert not voos.arrives_by(A, "2026-10-25", 15)


def test_earliest_hour_from_yaml_date_keys(cfg):
    import datetime
    cfg["dates"]["earliest_departure"] = {datetime.date(2027, 4, 23): 17}   # o YAML lê datas assim
    assert voos.earliest_hour(cfg, "2027-04-23") == 17


def test_per_pair_gives_several_options(cfg):
    legs = [leg("OPO", "AMS", "2027-04-25", 100), leg("OPO", "NRN", "2027-04-25", 60),
            leg("AMS", "OPO", "2027-04-28", 70), leg("NRN", "OPO", "2027-04-28", 50)]
    assert len(fw.build_trips(legs, cfg)) == 1
    trips = fw.build_trips(legs, cfg, per_pair=3)
    assert [t.total for t in trips] == [160, 170, 170]


def test_request_sends_top_n_and_keeps_state(cfg, tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(fw, "send_discord", capture(sent))
    r = fw.apply_request(cfg, "25/04", "28/04", 2, None, today=TODAY)
    fetch = fake_fetch({("OPO", "NRN"): 60, ("OPO", "AMS"): 120, ("AMS", "OPO"): 70, ("NRN", "OPO"): 200})
    fw.run(r, "teste", fetch=fetch, sleep=lambda s: None)
    assert len(sent) == 1 and "Pedido: teste" in sent[0] and sent[0].count("✈️") == 2


def test_request_with_no_flights_says_so(cfg, tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(fw, "send_discord", capture(sent))
    fw.run(cfg, "vazio", fetch=fake_fetch({}), sleep=lambda s: None)
    assert "Não encontrei" in sent[0]


# ---------------------------------------------------------------- fins de semana / bagagem
def test_parse_when_weekends():
    # TODAY = terça 20 out 2026
    assert fw.parse_when("fins de semana de novembro", TODAY) == [
        ("2026-11-06", "2026-11-08"), ("2026-11-13", "2026-11-15"),
        ("2026-11-20", "2026-11-22"), ("2026-11-27", "2026-11-29")]
    assert fw.parse_when("este fim de semana", TODAY) == [("2026-10-23", "2026-10-25")]
    assert len(fw.parse_when("próximos 3 fins de semana", TODAY)) == 3
    assert fw.parse_when("fds de outubro", TODAY) == [("2026-10-23", "2026-10-25"), ("2026-10-30", "2026-11-01")]
    assert fw.parse_when("março", TODAY)[0][0].startswith("2027-03")     # mês já passado -> ano seguinte
    with pytest.raises(ValueError):
        fw.parse_when("quando calhar", TODAY)


def test_request_with_quando(cfg):
    r = fw.apply_request(cfg, None, None, None, None, destino="Roma", quando="novembro", today=TODAY)
    assert fw.date_pairs(r)[0] == ("2026-11-06", "2026-11-08")
    assert voos.earliest_hour(r, "2026-11-06") == fw.LATE_HOUR          # sexta à noite por defeito
    assert r["alerts"]["summary_top_n"] == 4 and r["request"]["per_pair"] == 1
    assert "fins de semana 6 nov, 13 nov" in fw.request_title(r, "Roma")
    with pytest.raises(ValueError):
        fw.apply_request(cfg, "23/10", None, None, None, destino="Roma", quando="novembro", today=TODAY)


def test_bagagem(cfg):
    r = fw.apply_request(cfg, "23/10", "25/10", None, None, destino="MAD", bagagem="cabine", today=TODAY)
    assert r["search"]["carry_on_bags"] == 1 and "mala de cabine" in fw.request_title(r, "MAD")
    assert fw.parse_bags(None) == 0 and fw.parse_bags("nenhuma") == 0
    with pytest.raises(ValueError):
        fw.parse_bags("porão")


# ---------------------------------------------------------------- compra já
def test_trend_rise_alerts_once_per_streak():
    st = {}
    msgs = [fw.trend_signal(st, v, "t", 5, "X") for v in [200, 205, 212, 220, 230]]
    assert msgs[:3] == [None, None, None]
    assert "a subir" in msgs[3] and "200 → 205 → 212 → 220" in msgs[3]
    assert msgs[4] is None                                    # mesma subida, não repete
    fw.trend_signal(st, 210, "t", 5, "X")                     # desce: volta a poder avisar
    assert st["rise_alerted"] is False


def test_trend_small_rise_is_noise():
    st = {}
    msgs = [fw.trend_signal(st, v, "t", 5, "X") for v in [237, 238, 239, 240]]
    assert msgs == [None] * 4


def test_trend_new_low():
    st = {}
    for v in [240, 241, 239, 242, 240, 238]:
        assert fw.trend_signal(st, v, "t", 5, "X") is None
    assert "mais baixo" in fw.trend_signal(st, 230, "t", 5, "X")
    assert fw.trend_signal(st, 228, "t", 5, "X") is None      # só 2 € abaixo do novo mínimo


# ---------------------------------------------------------------- vigilâncias
@pytest.fixture
def discord(monkeypatch):
    sent = []
    monkeypatch.setattr(fw, "send_discord", capture(sent))
    return sent


def watch_paths(tmp_path):
    return {"state_path": tmp_path / "s.json", "watches_path": tmp_path / "w.json"}


def add_watch(cfg, paths, user, destino="MAD", maximo=None, fetch=None):
    req = {"acao": "vigiar", "destino": destino, "ida": "20/11", "volta": "22/11", "user": user}
    if maximo:
        req["max"] = maximo
    fw.handle_pedido(cfg, req, fetch=fetch or fake_fetch({}), sleep=lambda s: None, today=TODAY, **paths)


def test_vigiar_list_parar(cfg, tmp_path, discord):
    paths = watch_paths(tmp_path)
    fetch = fake_fetch({("OPO", "MAD"): 60, ("MAD", "OPO"): 50})
    req = {"acao": "vigiar", "destino": "Madrid", "ida": "20/11", "volta": "22/11", "max": 100, "user": "42"}
    assert fw.handle_pedido(cfg, req, fetch=fetch, sleep=lambda s: None, today=TODAY, **paths) == 0
    assert "Vigilância #1 criada" in discord[-1] and "110 €/pessoa" in discord[-1]
    watches = fw.load_watches(paths["watches_path"])
    assert watches[0]["max"] == 100 and "alerted_at_creation" not in watches[0]   # 110 > 100

    fw.handle_pedido(cfg, {"acao": "vigilancias"}, today=TODAY, **paths)
    assert "#1" in discord[-1] and "<@42>" in discord[-1]

    fw.handle_pedido(cfg, {"acao": "parar", "id": 1, "user": "99"}, today=TODAY, **paths)
    assert "só essa pessoa" in discord[-1]
    fw.handle_pedido(cfg, {"acao": "parar", "id": 1, "user": "42"}, today=TODAY, **paths)
    assert "parada" in discord[-1] and fw.load_watches(paths["watches_path"]) == []


def test_run_watches_alerts_once(cfg, tmp_path, discord):
    paths = watch_paths(tmp_path)
    cheap = fake_fetch({("OPO", "MAD"): 40, ("MAD", "OPO"): 40})
    fw.handle_pedido(cfg, {"acao": "vigiar", "destino": "MAD", "ida": "20/11", "volta": "22/11",
                           "max": 100, "user": "42"},
                     fetch=fake_fetch({("OPO", "MAD"): 90, ("MAD", "OPO"): 90}),
                     sleep=lambda s: None, today=TODAY, **paths)
    discord.clear()
    fw.run_watches(cfg, fetch=cheap, sleep=lambda s: None, today=TODAY, **paths)
    assert len(discord) == 1 and "<@42>" in discord[0] and "abaixo de 100" in discord[0]
    fw.run_watches(cfg, fetch=cheap, sleep=lambda s: None, today=TODAY, **paths)
    assert len(discord) == 1                                   # mesmo preço: não repete
    fw.run_watches(cfg, summary=True, fetch=cheap, sleep=lambda s: None, today=TODAY, **paths)
    assert "Resumo diário** <@42>" in discord[-1] and "80 €/pessoa" in discord[-1]


def test_daily_summary_is_per_person_with_top_n(cfg, tmp_path, discord):
    paths = watch_paths(tmp_path)
    add_watch(cfg, paths, user="42", destino="MAD", maximo=100)
    add_watch(cfg, paths, user="7", destino="Las Vegas")                # sem limite: só resumo
    add_watch(cfg, paths, user="42", destino="BCN")
    discord.clear()
    prices = {("OPO", "MAD"): 300, ("MAD", "OPO"): 300, ("OPO", "LAS"): 400, ("LAS", "OPO"): 400}
    fw.run_watches(cfg, summary=True, fetch=fake_fetch(prices), sleep=lambda s: None, today=TODAY, **paths)
    # uma mensagem por vigilância, sem alertas; a menção só na primeira de cada pessoa
    assert len(discord) == 3 and sum("Resumo diário" in m for m in discord) == 2
    mine = "\n".join(m for m in discord if "OPO ⇄ MAD" in m or "OPO ⇄ BCN" in m)
    rodrigo = next(m for m in discord if "<@7>" in m)
    assert mine.count("<@42>") == 1
    assert "#1 OPO ⇄ MAD" in mine and "limite 100 €" in mine and "#3 OPO ⇄ BCN" in mine
    assert "Para já não encontrei voos" in mine               # BCN sem voos
    assert "#2 OPO ⇄ LAS" in rodrigo and "800 €/pessoa" in rodrigo and "MAD" not in rodrigo


def test_resumo_only_shows_your_trips_and_keeps_state(cfg, tmp_path, discord):
    paths = watch_paths(tmp_path)
    add_watch(cfg, paths, user="42", destino="MAD")
    add_watch(cfg, paths, user="7", destino="LAS")
    prices = {("OPO", "MAD"): 30, ("MAD", "OPO"): 30, ("OPO", "LAS"): 400, ("LAS", "OPO"): 400}
    fw.handle_pedido(cfg, {"acao": "resumo", "user": "7"}, fetch=fake_fetch(prices),
                     sleep=lambda s: None, today=TODAY, **paths)
    assert "📊 **Resumo**" in discord[-1] and "LAS" in discord[-1] and "MAD" not in discord[-1]
    assert not paths["state_path"].exists()
    fw.handle_pedido(cfg, {"acao": "resumo", "user": "99"}, today=TODAY, **paths)
    assert discord[-1].startswith("❌") and "/vigiar" in discord[-1]


def test_watch_already_under_limit_not_realerted(cfg, tmp_path, discord):
    paths = watch_paths(tmp_path)
    fetch = fake_fetch({("OPO", "MAD"): 40, ("MAD", "OPO"): 40})
    fw.handle_pedido(cfg, {"acao": "vigiar", "destino": "MAD", "ida": "20/11", "volta": "22/11", "max": 100},
                     fetch=fetch, sleep=lambda s: None, today=TODAY, **paths)
    assert "já está abaixo" in discord[-1]
    discord.clear()
    fw.run_watches(cfg, fetch=fetch, sleep=lambda s: None, today=TODAY, **paths)
    assert discord == []                                       # já tinha sido mostrado ao criar


def test_expired_watches_are_ignored(cfg, tmp_path, discord):
    paths = watch_paths(tmp_path)
    fw.handle_pedido(cfg, {"acao": "vigiar", "destino": "MAD", "ida": "20/11", "volta": "22/11", "max": 100},
                     fetch=fake_fetch({}), sleep=lambda s: None, today=TODAY, **paths)
    later = __import__("datetime").date(2026, 12, 1)
    assert fw.active_watches(fw.load_watches(paths["watches_path"]), later) == []


def test_vigiar_without_max_never_alerts(cfg, tmp_path, discord):
    paths = watch_paths(tmp_path)
    cheap = fake_fetch({("OPO", "MAD"): 10, ("MAD", "OPO"): 10})
    add_watch(cfg, paths, user="42", fetch=cheap)
    assert "Vigilância #1 criada" in discord[-1] and "limite" not in discord[-1]
    assert fw.load_watches(paths["watches_path"])[0]["max"] is None
    discord.clear()
    fw.run_watches(cfg, fetch=cheap, sleep=lambda s: None, today=TODAY, **paths)
    assert discord == []
    fw.handle_pedido(cfg, {"acao": "vigiar", "destino": "MAD", "ida": "20/11", "volta": "22/11", "max": 0},
                     today=TODAY, **paths)
    assert discord[-1].startswith("❌")


def test_watch_limit_is_per_person(cfg, tmp_path, discord, monkeypatch):
    monkeypatch.setattr(fw, "MAX_WATCHES", 1)
    paths = watch_paths(tmp_path)
    add_watch(cfg, paths, user="42")
    add_watch(cfg, paths, user="7")
    assert "#2 criada" in discord[-1]
    add_watch(cfg, paths, user="42")
    assert discord[-1].startswith("❌ Já tens 1")


def test_format_arrival_next_day():
    class A:
        date, time = (2026, 11, 16), (8, 10)
    assert voos.format_arrival(A, "2026-11-15") == "08:10 (+1 dia)"
    A.date = (2026, 11, 15)
    assert voos.format_arrival(A, "2026-11-15") == "08:10"


def test_countries():
    assert fw.resolve_airports("Holanda") == ["AMS", "EIN", "RTM"]
    assert fw.resolve_airports("Países  Baixos") == ["AMS", "EIN", "RTM"]
    assert fw.resolve_airports("holanda, BRU") == ["AMS", "EIN", "RTM", "BRU"]
    assert "MAD" in fw.resolve_airports("espanha")
    assert fw.resolve_airports("Las Vegas") == ["LAS"]                    # cidade com várias palavras
    assert fw.resolve_airports("nova  iorque, LIS") == ["JFK", "EWR", "LIS"]


def test_country_request(cfg):
    r = fw.apply_request(cfg, None, None, None, None, destino="Itália", quando="novembro", today=TODAY)
    assert len(r["airports"]) == 8 and r["roundtrip_airports"] == ["FCO", "CIA", "MXP"]
    assert fw.request_title(r, "Itália").startswith("OPO ⇄ Itália (FCO, CIA")


def test_user_error_does_not_fail_workflow(cfg, tmp_path, discord):
    rc = fw.handle_pedido(cfg, {"acao": "flight", "destino": "Atlântida", "ida": "1/11", "volta": "3/11"},
                          today=TODAY, **watch_paths(tmp_path))
    assert rc == 0 and discord[-1].startswith("❌")


def _fake_google_page(best, other):
    """Página mínima com o mesmo formato de dados do Google Flights."""
    import json as _json

    def entry(price, airline):
        seg = [None] * 22
        seg[3], seg[4], seg[5], seg[6] = "OPO", "Porto", "Amesterdão", "AMS"
        seg[8], seg[10], seg[11], seg[17] = [15], [18, 35], 155, "A320"
        seg[20], seg[21] = [2027, 4, 23], [2027, 4, 23]
        extras = [None] * 9
        flight = [None] * 23
        flight[0], flight[1], flight[2], flight[22] = "JUST", [airline], [seg], extras
        return [flight, [[None, price]]]

    payload = [None] * 8
    payload[2] = [[entry(p, a) for p, a in best]] if best else None
    payload[3] = [[entry(p, a) for p, a in other]]
    payload[7] = [None, [[], []]]
    js = "AF_initDataCallback({key: 'ds:1', data:" + _json.dumps(payload) + ", sideChannel: {}});"
    return f'<html><script class="ds:1">{js}</script></html>'


def test_parse_flights_reads_best_list_too():
    page = _fake_google_page(best=[(77, "Transavia")], other=[(97, "Air Europa"), (128, "Vueling")])
    found = sorted((f.price, f.airlines[0]) for f in voos.parse_flights(page))
    assert found == [(77, "Transavia"), (97, "Air Europa"), (128, "Vueling")]
    page = _fake_google_page(best=None, other=[(97, "Air Europa")])
    assert [f.price for f in voos.parse_flights(page)] == [97]
    with pytest.raises(RuntimeError):
        voos.parse_flights("<html>Antes de continuar</html>")


# ---------------------------------------------------------------- origens alternativas
def test_extra_origins_add_searches_and_home_cost(cfg):
    cfg["origins"] = {"LIS": {"name": "Lisboa", "ground_cost": 30, "lead_hours": 4, "ground_time": "~3h"}}
    cfg["extra_origins"] = {"LIS": ["AMS"]}
    s = voos.build_searches(cfg)
    assert ("LIS", "AMS", "2027-04-25", None) in s and ("AMS", "LIS", "2027-04-28", None) in s
    assert not any(x[0] == "LIS" and x[1] == "NRN" for x in s)          # só para os destinos pedidos
    legs = [leg("LIS", "AMS", "2027-04-25", 40), leg("OPO", "AMS", "2027-04-25", 100),
            leg("AMS", "OPO", "2027-04-28", 70)]
    t = fw.build_trips(legs, cfg)[0]
    assert t.out.frm == "LIS" and t.total == 40 + 30 + 70                # 40 + comboio Porto-Lisboa
    msg = alert_text(t, cfg)
    assert "+30 € OPO → Lisboa" in msg and "OPO ⇄ Lisboa: ~3h" in msg


def test_request_multiple_origins(cfg):
    cfg["origins"] = {"LIS": {"name": "Lisboa", "ground_cost": 30, "lead_hours": 4}}
    r = fw.apply_request(cfg, "23/10", "25/10", None, None, destino="MAD", origem="porto e lisboa", today=TODAY)
    assert r["origin"] == "OPO" and r["search_origins"] == {"LIS": None}
    r = fw.apply_request(cfg, "23/10", "25/10", None, None, destino="MAD", today=TODAY)
    assert r["search_origins"] == {}                                     # não herda as do Koningsdag
    assert "LIS" not in voos.origin_codes(r)


# ---------------------------------------------------------------- alojamento
def test_stay_links(cfg):
    t = fw.Trip(leg("OPO", "AMS", "2027-04-24", 88), leg("AMS", "OPO", "2027-05-01", 70), 0, 0)
    field = mensagens.stay_links(t, cfg)
    links = field["name"] + field["value"]
    assert "Alojamento em Amsterdam" in links
    assert "checkin=2027-04-24&checkout=2027-05-01" in links and "group_adults=2" in links
    cfg["stay_city"] = "Utrecht"
    assert "Alojamento em Utrecht" in mensagens.stay_links(t, cfg)["name"]
    t2 = fw.Trip(leg("OPO", "XXX", "2027-04-24", 88), leg("XXX", "OPO", "2027-05-01", 70), 0, 0)
    cfg["stay_city"] = None
    assert mensagens.stay_links(t2, cfg) is None


# ---------------------------------------------------------------- botões
def test_watch_button(cfg):
    r = fw.apply_request(cfg, "tarde 23/10", "cedo 25/10", None, None, destino="Madrid", today=TODAY)
    t = fw.Trip(leg("OPO", "MAD", "2026-10-23", 60), leg("MAD", "OPO", "2026-10-25", 50), 0, 0)
    b = fw.watch_button("👀 Vigiar", t, r)
    assert b["custom_id"] == "v|Madrid|2026-10-23|2026-10-25|17|15|0|"
    assert len(fw.button_rows([b] * 7)) == 2


# ---------------------------------------------------------------- /explorar
def test_explore_ranks_cities(cfg, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fw, "send_discord", lambda text, dry=False, rows=None, embeds=None:
                        calls.append(("\n".join(mensagens.embed_text(e) for e in embeds), rows)))
    cfg["explore"] = {"Roma": ["FCO", "CIA"], "Madrid": ["MAD"], "Praga": ["PRG"]}
    prices = {("OPO", "FCO"): 60, ("CIA", "OPO"): 30, ("OPO", "MAD"): 40, ("MAD", "OPO"): 40,
              ("OPO", "CIA"): 90, ("FCO", "OPO"): 80}
    fw.handle_pedido(cfg, {"acao": "explorar", "quando": "este fim de semana", "top": 5},
                     fetch=fake_fetch(prices), sleep=lambda s: None, today=TODAY, **watch_paths(tmp_path))
    text, rows = calls[-1]
    assert text.index("🥇 Madrid · 80 €") < text.index("🥈 Roma · 90 €")
    assert "🛫 OPO → FCO" in text and "🛬 CIA → OPO" in text                # mistura aeroportos
    assert "Praga" not in text                                           # sem voos
    assert [b["label"] for b in rows[0]["components"]] == ["👀 Madrid", "👀 Roma"]
    assert rows[0]["components"][1]["custom_id"].startswith("v|FCO,CIA|2026-10-23|2026-10-25|17|")


def test_explore_max_filter(cfg, tmp_path, discord):
    cfg["explore"] = {"Madrid": ["MAD"]}
    fw.handle_pedido(cfg, {"acao": "explorar", "quando": "este fim de semana", "max": 50},
                     fetch=fake_fetch({("OPO", "MAD"): 40, ("MAD", "OPO"): 40}),
                     sleep=lambda s: None, today=TODAY, **watch_paths(tmp_path))
    assert "abaixo de 50" in discord[-1]


def test_parallel_search_same_result(cfg):
    fetch = fake_fetch({("OPO", "AMS"): 100, ("AMS", "OPO"): 70})
    a, _ = fw.search_all(cfg, fetch, lambda s: None)
    cfg["search"]["workers"] = 4
    b, _ = fw.search_all(cfg, fetch, lambda s: None)
    assert sorted(x.key for x in a) == sorted(x.key for x in b)


# ---------------------------------------------------------------- /historico
def test_historico_defaults_to_your_first_watch(cfg, tmp_path, discord, monkeypatch):
    paths = watch_paths(tmp_path)
    add_watch(cfg, paths, user="7", destino="LAS")
    add_watch(cfg, paths, user="42", destino="MAD", maximo=150)
    for price in [170, 160, 165]:
        fw.run_watches(cfg, fetch=fake_fetch({("OPO", "MAD"): price - 70, ("MAD", "OPO"): 70}),
                       sleep=lambda s: None, today=TODAY, **paths)
    sent = []
    monkeypatch.setattr(fw, "send_discord_file", lambda text, data, name, dry=False: sent.append((text, data)))
    fw.handle_pedido(cfg, {"acao": "historico", "user": "42"}, today=TODAY, **paths)
    text, png = sent[0]
    assert "vigilância #2" in text and "Agora **165 €** · mínimo 160 €" in text
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_historico_needs_data(cfg, tmp_path, discord):
    paths = watch_paths(tmp_path)
    fw.handle_pedido(cfg, {"acao": "historico", "user": "42"}, today=TODAY, **paths)
    assert discord[-1].startswith("❌") and "/vigiar" in discord[-1]
    add_watch(cfg, paths, user="42")
    fw.handle_pedido(cfg, {"acao": "historico", "user": "42"}, today=TODAY, **paths)
    assert discord[-1].startswith("❌ Ainda não há medições")


def test_other_origin_needs_time_to_get_there(cfg, monkeypatch):
    cfg["origins"] = {"LIS": {"name": "Lisboa", "ground_cost": 30, "lead_hours": 4}}
    cfg["search_origins"] = {"LIS": None}

    class F:
        def __init__(self, price, dep, arr):
            self.price, self.airlines = price, ["Transavia"]
            seg = type("S", (), {})()
            seg.departure = type("D", (), {"time": (dep, 0), "date": (2027, 4, 24)})()
            seg.arrival = type("A", (), {"time": (arr, 0), "date": (2027, 4, 24)})()
            self.flights = [seg]

    monkeypatch.setattr(voos, "_consent_fetcher", lambda: type("X", (), {"fetch_html": lambda s, q: ""})())
    monkeypatch.setattr(voos, "parse_flights", lambda html: [F(54, 8, 11), F(80, 12, 15)])
    early = fw.fetch_cheapest("LIS", "AMS", "2027-04-24", None, cfg)
    assert [leg.depart for leg in early] == ["12:00"]           # 08:00 não dá: 6h + 4h = 10h
    monkeypatch.setattr(voos, "parse_flights", lambda html: [F(54, 15, 21), F(80, 12, 19)])
    back = fw.fetch_cheapest("AMS", "LIS", "2027-04-24", None, cfg)
    assert [leg.arrive for leg in back] == ["19:00"]            # chegar a Lisboa às 21h já não dá


# ---------------------------------------------------------------- feriados e pontes
def test_easter_and_holidays():
    assert datas.easter(2026) == __import__("datetime").date(2026, 4, 5)
    assert datas.easter(2027) == __import__("datetime").date(2027, 3, 28)
    h = datas.pt_holidays(2027, {"06-24": "São João"})
    names = set(h.values())
    assert {"Carnaval", "Sexta-feira Santa", "Corpo de Deus", "São João", "Natal"} <= names


def test_long_weekends():
    lw = datas.long_weekends(TODAY, {"06-24": "São João"})
    by_name = {n: (o, r) for o, r, n in lw}
    assert by_name["Imaculada Conceição (ponte na segunda)"] == ("2026-12-04", "2026-12-08")   # ter
    assert by_name["Natal"] == ("2026-12-24", "2026-12-27")                                   # sex
    assert by_name["São João (ponte na sexta)"] == ("2027-06-23", "2027-06-27")               # qui
    assert not any("25 de Abril" in n for _, _, n in lw)                                      # domingo


def test_request_with_holidays(cfg):
    r = fw.apply_request(cfg, None, None, None, None, destino="MAD", quando="pontes de dezembro", today=TODAY)
    assert fw.date_pairs(r) == [("2026-11-27", "2026-12-01"), ("2026-12-04", "2026-12-08"),
                                ("2026-12-24", "2026-12-27"), ("2026-12-31", "2027-01-03")]
    assert voos.earliest_hour(r, "2026-12-24") == fw.LATE_HOUR
    title = fw.request_title(r, "MAD")
    assert "Imaculada Conceição (ponte na segunda) (sex 4 dez → ter 8 dez)" in title
    t = fw.Trip(leg("OPO", "MAD", "2026-12-24", 60), leg("MAD", "OPO", "2026-12-27", 50), 0, 0)
    assert "🎉 Natal" in alert_text(t, r)
    assert len(fw.parse_holidays("próximos 2 feriados", TODAY)[0]) == 2


# ---------------------------------------------------------------- 2 pessoas
def test_price_is_per_person_when_searching_for_two(cfg, monkeypatch):
    class F:
        price, airlines = 176, ["Transavia"]
        seg = type("S", (), {})()
        seg.departure = type("D", (), {"time": (21, 20), "date": (2027, 4, 24)})()
        seg.arrival = type("A", (), {"time": (23, 0), "date": (2027, 4, 24)})()
        flights = [seg]

    monkeypatch.setattr(voos, "_consent_fetcher", lambda: type("X", (), {"fetch_html": lambda s, q: ""})())
    monkeypatch.setattr(voos, "parse_flights", lambda html: [F()])
    (found,) = fw.fetch_cheapest("OPO", "AMS", "2027-04-24", None, cfg)
    assert found.price == 88 and found.adults == 2
    r = fw.apply_request(cfg, "20/11", "22/11", None, None, destino="MAD", pessoas=4, today=TODAY)
    assert r["search"]["passengers"] == 4


# ---------------------------------------------------------------- cartões (embeds)
def test_trip_embed_layout(cfg):
    t = fw.Trip(leg("OPO", "NRN", "2027-04-25", 60), leg("AMS", "OPO", "2027-04-28", 70, "Vueling"), 30, 0)
    e = fw.trip_embed(t, cfg, rank=1, color=fw.GREEN)
    assert e["title"] == "✈️ 1. 160 €/pessoa · dom 25 abr → qua 28 abr" and e["color"] == fw.GREEN
    ida, volta, stay = e["fields"]
    assert ida["inline"] and volta["inline"] and not stay["inline"]
    assert ida["name"] == "🛫 Ida · dom 25 abr" and "**OPO → NRN** · **60 €**" in ida["value"]
    assert volta["name"] == "🛬 Volta · qua 28 abr" and "comboio" not in volta["value"]
    assert "[Google Flights](http://example/x)" in ida["value"]
    assert e["footer"]["text"] == "🚆 Weeze (NRN): ~2h30"                   # uma vez, no rodapé


def test_split_embeds_respects_discord_limits():
    big = {"title": "x", "description": "y" * 1500}
    assert [len(c) for c in mensagens.split_embeds([big] * 5)] == [3, 2]          # 6000 caracteres no total
    small = {"title": "x"}
    assert [len(c) for c in mensagens.split_embeds([small] * 23)] == [10, 10, 3]  # 10 cartões por mensagem


def test_send_discord_text_then_embeds_and_buttons(monkeypatch):
    posts = []

    class R:
        status_code, text = 200, ""

        def raise_for_status(self):
            pass

    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "http://hook")
    monkeypatch.setattr(mensagens.requests, "post", lambda url, json, timeout: posts.append(json) or R())
    monkeypatch.setattr(fw.time, "sleep", lambda s: None)
    rows = fw.button_rows([{"type": 2, "label": "b", "custom_id": "c"}])
    fw.send_discord("olá <@42>", embeds=[{"title": "t"}] * 12, components=rows)
    assert len(posts) == 2
    assert posts[0]["content"] == "olá <@42>" and len(posts[0]["embeds"]) == 10   # menção no texto
    assert "content" not in posts[1] and len(posts[1]["embeds"]) == 2 and posts[1]["components"] == rows


def test_explore_splits_many_cities_into_cards(cfg, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fw, "send_discord", lambda text, dry=False, rows=None, embeds=None: calls.append(embeds))
    codes = ["MAD", "BCN", "SVQ", "PMI", "STN", "ORY", "FCO", "BGY", "VCE", "NAP", "AMS", "CRL"]
    cfg["explore"] = {c: [c] for c in codes}
    prices = {k: 50 for c in codes for k in (("OPO", c), (c, "OPO"))}
    fw.handle_pedido(cfg, {"acao": "explorar", "quando": "este fim de semana", "top": 25},
                     fetch=fake_fetch(prices), sleep=lambda s: None, today=TODAY, **watch_paths(tmp_path))
    embeds = calls[-1]
    assert [len(e["fields"]) for e in embeds] == [10, 2]
    assert "title" in embeds[0] and "footer" in embeds[-1]


def test_vigilancias_card_does_not_ping(cfg, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fw, "send_discord", lambda text, dry=False, rows=None, embeds=None:
                        calls.append((text, embeds)))
    paths = watch_paths(tmp_path)
    add_watch(cfg, paths, user="42", maximo=100)
    fw.handle_pedido(cfg, {"acao": "vigilancias"}, today=TODAY, **paths)
    text, (embed,) = calls[-1]
    assert text == "" and embed["fields"][0]["name"].startswith("#1 OPO ⇄ MAD")
    assert "<@42>" in embed["fields"][0]["value"] and "limite **100 €**" in embed["fields"][0]["value"]


# ---------------------------------------------------------------- cópia de segurança
def test_backup_zips_data(tmp_path, monkeypatch):
    import io
    import zipfile
    sent = []
    monkeypatch.setattr(fw, "send_discord_file", lambda text, data, name, dry=False, mime=None, url=None:
                        sent.append((text, data, name, mime)))
    paths = watch_paths(tmp_path)
    assert fw.backup(**paths) == 0 and sent == []                         # sem dados: não envia nada
    fw.save_watches([{"id": 1}, {"id": 2}], paths["watches_path"])
    fw.save_state({"watch:1": {"last_seen": 99}}, paths["state_path"])
    fw.backup(today=TODAY, **paths)
    text, data, name, mime = sent[0]
    assert name == f"flightbot-data-{TODAY.isoformat()}.zip" and mime == "application/zip"
    assert "2 vigilâncias" in text
    z = zipfile.ZipFile(io.BytesIO(data))
    assert sorted(z.namelist()) == ["s.json", "w.json"] and b"99" in z.read("s.json")


# ---------------------------------------------------------------- ficheiros
def test_corrupt_watches_stop_instead_of_wiping(tmp_path):
    p = tmp_path / "w.json"
    p.write_text('[{"id": 1}, {"id"', encoding="utf-8")            # cortado a meio
    with pytest.raises(RuntimeError, match="estragado"):
        fw.load_watches(p)
    assert p.exists()                                                # não mexe no ficheiro


def test_corrupt_state_is_set_aside(tmp_path):
    p = tmp_path / "s.json"
    p.write_text('{"watch:1": {', encoding="utf-8")
    assert fw.load_state(p) == {}
    assert not p.exists() and len(list(tmp_path.glob("s.json.estragado-*"))) == 1


def test_write_json_is_atomic(tmp_path, monkeypatch):
    p = tmp_path / "w.json"
    fw.save_watches([{"id": 1}], p)

    def boom(*a, **k):
        raise OSError("o processo morreu a meio")

    monkeypatch.setattr(fw.json, "dump", boom)
    with pytest.raises(OSError):
        fw.save_watches([{"id": 2}], p)
    assert fw.load_watches(p) == [{"id": 1}]                         # o antigo fica inteiro


# ---------------------------------------------------------------- alojamento (Airbnb)
def _airbnb_page(results):
    import base64
    import json
    rows = []
    for room, price, rating, discounted in results:
        comps = ([{"originalPrice": f"{price + 50}\u00a0€"}, {"discountedPrice": f"{price}\u00a0€"}]
                 if discounted else [{"price": f"{price}\u00a0€"}])
        rows.append({"title": f"Casa {room}", "avgRatingLocalized": rating,
                     "structuredDisplayPrice": {"primaryLine": {"orderedComponents": comps}},
                     "demandStayListing": {"id": base64.b64encode(f"DemandStayListing:{room}".encode()).decode()}})
    data = {"niobeClientData": [[None, {"data": {"presentation": {"staysSearch": {"results": {
        "searchResults": rows}}}}}]]}
    return f'<script id="data-deferred-state-0" type="application/json">{json.dumps(data)}</script>'


def test_parse_airbnb_cheapest_and_well_rated():
    page = _airbnb_page([(1, 300, "4,9 (200)", False), (2, 210, "Novo", False),
                         (3, 1234, "4,95 (50)", False), (4, 250, "4,8 (40)", True)])
    p = alojamento.parse_stays(page, "2027-02-12", "2027-02-15", 2)
    assert p.count == 4 and p.cheapest.total == 210                      # sem avaliações, mas o mais barato
    assert p.good.total == 250 and p.good.rating == 4.8                  # com desconto: conta o descontado
    assert p.good.url == "https://www.airbnb.pt/rooms/4?check_in=2027-02-12&check_out=2027-02-15&adults=2"
    assert alojamento.parse_stays("<html>bloqueado</html>", "a", "b", 2) is None


def test_card_with_stay_prices(cfg, monkeypatch):
    t = fw.Trip(leg("OPO", "AMS", "2027-04-25", 60), leg("AMS", "OPO", "2027-04-28", 70), 0, 0)
    good = alojamento.Stay(360, "Casa", 4.83, 120, "http://room/2")
    prices = alojamento.StayPrices(alojamento.Stay(300, "Casa", None, 0, "http://room/1"), good, 18)
    calls = []
    monkeypatch.setattr(alojamento, "fetch_stays", lambda *q: calls.append(q) or prices)
    assert fw.find_stays([t], cfg) == {}                                   # desligado no config
    cfg["stays"] = {"airbnb": True}
    stays = fw.find_stays([t, t], cfg)
    assert calls == [("Amsterdam", "2027-04-25", "2027-04-28", 2)]         # não repete a mesma pesquisa
    text = mensagens.embed_text(fw.trip_embed(t, cfg, stays=stays))
    assert "Airbnb desde **[300 €](http://room/1)** (100 €/noite)" in text
    assert "bem avaliado: **[360 €](http://room/2)** ★ 4,83 (120)" in text
    assert "✈️ + 🏨 desde **280 €/pessoa**" in text                       # 130 + 300 / 2


# ---------------------------------------------------------------- datas flexíveis
def test_parse_nights_and_windows():
    assert datas.parse_nights("4") == (4, 4) and datas.parse_nights("3-5") == (3, 5)
    assert datas.parse_nights("3 a 5 noites") == (3, 5) and datas.parse_nights(None) == datas.FLEX_NIGHTS
    with pytest.raises(ValueError):
        datas.parse_nights("40")
    assert datas.parse_window("entre 20/04 e 30/04", TODAY) == ("2027-04-20", "2027-04-30")
    assert datas.parse_window("de 28/12 a 03/01", TODAY) == ("2026-12-28", "2027-01-03")   # passa o ano
    assert datas.parse_window("fins de semana de novembro", TODAY) is None
    assert datas.month_window("maio", TODAY) == ("2027-05-01", "2027-05-31")
    assert datas.month_window("outubro", TODAY) == ("2026-10-20", "2026-10-31")             # a partir de hoje
    assert datas.month_window("fins de semana de maio", TODAY) is None


def test_flexible_request(cfg):
    r = fw.apply_request(cfg, None, None, None, None, destino="MAD", quando="entre 20/04 e 30/04",
                         noites="3-5", today=TODAY)
    d = r["dates"]
    assert d["flexible"] and d["outbound"] == ["2027-04-20", "2027-04-27"] and d["return"] == ["2027-04-23", "2027-04-30"]
    pairs = fw.date_pairs(r)
    assert all(3 <= (datas.date.fromisoformat(b) - datas.date.fromisoformat(a)).days <= 5 for a, b in pairs)
    assert ("2027-04-20", "2027-04-25") in pairs and ("2027-04-27", "2027-04-30") in pairs
    assert r["roundtrip_airports"] == [] and r["search"]["workers"] > 1          # muitas datas: só idas soltas
    assert r["alerts"]["summary_top_n"] == 5
    assert "datas flexíveis entre ter 20 abr e sex 30 abr, 3 a 5 noites" in fw.request_title(r, "MAD")
    m = fw.apply_request(cfg, None, None, None, None, destino="MAD", quando="maio", noites="4", today=TODAY)
    assert m["dates"]["outbound"] == ["2027-05-01", "2027-05-27"]
    w = fw.apply_request(cfg, None, None, None, None, destino="MAD", quando="fins de semana de maio", today=TODAY)
    assert "flexible" not in w["dates"]                                           # sem noites: fins de semana


def test_flexible_limits(cfg):
    with pytest.raises(ValueError, match="máximo é 45"):
        fw.apply_request(cfg, None, None, None, None, destino="MAD", quando="entre 01/04 e 30/06", today=TODAY)
    with pytest.raises(ValueError, match="não cabem"):
        fw.apply_request(cfg, None, None, None, None, destino="MAD", quando="entre 20/04 e 22/04",
                         noites="4", today=TODAY)
    with pytest.raises(ValueError, match="pesquisas"):
        fw.apply_request(cfg, None, None, None, None, destino="Itália", quando="entre 01/04 e 15/05",
                         origem="todas", today=TODAY)


def test_flexible_shows_best_day_to_leave(cfg, monkeypatch):
    sent = []
    monkeypatch.setattr(fw, "send_discord", capture(sent))

    def fetch(frm, to, day, ret, cfg):                 # ida mais barata a 22, volta mais barata a 26
        price = {"2027-04-22": 30, "2027-04-26": 20}.get(day, 80)
        return leg(frm, to, day, price) if not ret else None

    r = fw.apply_request(cfg, None, None, None, None, destino="MAD", quando="entre 20/04 e 30/04",
                         noites="3-5", today=TODAY)
    fw.run(r, "flex", fetch=fetch, sleep=lambda s: None)
    text = sent[0]
    first = text.index("✈️ 1.")
    assert "50 €/pessoa · qui 22 abr → seg 26 abr" in text[first:first + 60]
    assert text.count("· qui 22 abr →") == 1                                   # um cartão por dia de ida


def test_scheduled_checks_only_look_up_stays_for_the_summary(cfg, tmp_path, discord, monkeypatch):
    calls = []
    monkeypatch.setattr(alojamento, "fetch_stays", lambda *q: calls.append(q))
    cfg["stays"] = {"airbnb": True}
    paths = watch_paths(tmp_path)
    add_watch(cfg, paths, user="42")
    prices = fake_fetch({("OPO", "MAD"): 30, ("MAD", "OPO"): 30})
    calls.clear()
    fw.run_watches(cfg, fetch=prices, sleep=lambda s: None, today=TODAY, **paths)
    assert calls == []                                          # verificação: não vai ao Airbnb
    fw.run_watches(cfg, summary=True, fetch=prices, sleep=lambda s: None, today=TODAY, **paths)
    assert calls                                                # resumo: vai


def test_explore_refuses_flexible_window(cfg, tmp_path, discord):
    cfg["explore"] = {"Madrid": ["MAD"]}
    fw.handle_pedido(cfg, {"acao": "explorar", "quando": "entre 20/04 e 30/04"}, today=TODAY,
                     **watch_paths(tmp_path))
    assert discord[-1].startswith("❌") and "datas flexíveis" in discord[-1]
