"""Os comandos do FlightBot no Discord. O bot (src/bot.py) regista-os ao
arrancar, por isso basta mudar aqui e reiniciar o serviço."""

STRING, INTEGER = 3, 4

DESTINO = {"type": STRING, "name": "destino", "required": True,
           "description": "Cidade, país ou código do aeroporto, ex. Madrid, Holanda, Las Vegas, MAD"}
TRIP_OPTIONS = [
    {"type": STRING, "name": "ida",
     "description": "Dia da ida, ex. 23/10 ou 'tarde 23/10' (sair a partir das 17h)"},
    {"type": STRING, "name": "volta",
     "description": "Dia da volta, ex. 25/10 ou 'cedo 25/10' (chegar a casa até às 15h)"},
    {"type": STRING, "name": "quando",
     "description": "Em vez de ida/volta: 'fins de semana de novembro', 'pontes de dezembro', 'entre 20/04 e 30/04'"},
    {"type": STRING, "name": "noites",
     "description": "Datas flexíveis: quantas noites, ex. 4 ou 3-5 (com quando:'entre 20/04 e 30/04' ou 'maio')"},
    {"type": INTEGER, "name": "pessoas", "min_value": 1, "max_value": 9,
     "description": "Quantas pessoas (por defeito 2): confirma que há lugar para todos ao mesmo preço"},
    {"type": INTEGER, "name": "sair_depois", "min_value": 0, "max_value": 23,
     "description": "Só idas a partir desta hora (ex. 18)"},
    {"type": INTEGER, "name": "chegar_ate", "min_value": 0, "max_value": 23,
     "description": "Só voltas a chegar a casa até esta hora (ex. 14)"},
    {"type": STRING, "name": "bagagem", "description": "Incluir mala de cabine no preço",
     "choices": [{"name": "com mala de cabine", "value": "cabine"}]},
    {"type": STRING, "name": "origem",
     "description": "Aeroporto(s) de partida: OPO (defeito), 'OPO,LIS' ou 'todas' (Porto, Lisboa, Vigo...)"},
]

COMMANDS = [
    {
        "name": "flight",
        "description": "Procura os voos mais baratos (ida e volta) a partir do Porto",
        "options": [DESTINO] + TRIP_OPTIONS + [
            {"type": INTEGER, "name": "top", "min_value": 1, "max_value": 10,
             "description": "Quantas opções mostrar (por defeito 3)"},
        ],
    },
    {
        "name": "vigiar",
        "description": "Vigia uma viagem: entra no teu resumo diário e avisa quando baixar do max",
        "options": [DESTINO] + TRIP_OPTIONS + [
            {"type": INTEGER, "name": "max", "min_value": 1,
             "description": "Avisar quando ficar abaixo deste preço por pessoa, ida e volta (€). Vazio = só resumo"},
        ],
    },
    {
        "name": "resumo",
        "description": "O teu resumo agora: o top 5 de cada viagem que estás a vigiar",
    },
    {
        "name": "explorar",
        "description": "Para onde é mais barato? Testa ~25 destinos e mostra o ranking",
        "options": [o for o in TRIP_OPTIONS if o["name"] not in ("origem", "noites")] + [
            {"type": INTEGER, "name": "max", "min_value": 1,
             "description": "Só destinos até este preço por pessoa (€)"},
            {"type": INTEGER, "name": "top", "min_value": 1, "max_value": 25,
             "description": "Quantos destinos mostrar (por defeito 10)"},
        ],
    },
    {
        "name": "historico",
        "description": "Gráfico da evolução do preço de uma vigilância",
        "options": [{"type": INTEGER, "name": "id", "min_value": 1,
                     "description": "Número da vigilância (vazio = a tua primeira)"}],
    },
    {
        "name": "vigilancias",
        "description": "Mostra as vigilâncias ativas",
    },
    {
        "name": "parar",
        "description": "Para uma vigilância",
        "options": [{"type": INTEGER, "name": "id", "required": True, "min_value": 1,
                     "description": "Número da vigilância (vê com /vigilancias)"}],
    },
]
