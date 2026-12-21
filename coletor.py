#!/usr/bin/env python3
"""
Voos saindo de Ribeirão Preto (RAO): busca no Google Voos, painel e alertas por e-mail.

Primeiro busca, rota por rota, as datas dos focos de config.json (ex.: João Pessoa de 15 a
31/03). Depois, para cada um dos próximos dias_a_frente dias, faz uma busca "Explorar" do
Google Voos para cada região de config.json (Brasil). Cada busca devolve dezenas de destinos com
o menor preço do dia; ficam só os destinos listados em config.json. O destino da lista que
o Explorar não trouxer numa data é buscado direto, rota por rota (até max_consultas_extras),
revezando entre as execuções os pares data × destino buscados há mais tempo.

Uso:
  python coletor.py                  busca, atualiza o painel e envia os e-mails devidos
  python coletor.py --sem-email      busca e atualiza o painel, sem enviar e-mail
  python coletor.py --forcar-resumo  envia o resumo do dia mesmo que já tenha sido enviado

Segredos (variáveis de ambiente): EMAIL_REMETENTE, EMAIL_SENHA_APP, EMAIL_DESTINO,
EMAIL_SMTP_HOST, EMAIL_SMTP_PORTA e PAINEL_URL (opcional).
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import random
import smtplib
import ssl
import sys
import time
import unicodedata
import urllib.parse
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parent
CFG = json.loads((RAIZ / "config.json").read_text(encoding="utf-8"))
TZ = ZoneInfo(CFG.get("fuso", "America/Sao_Paulo"))
# Cidades de saída. Cada uma tem os próprios dados em docs/data/<código>/.
ORIGENS: list[dict] = CFG.get("origens") or [{"codigo": CFG["origem"], "nome": CFG["origem_nome"]}]
REGIOES: dict[str, str] = CFG["regioes"]  # nome da região -> id do Google (knowledge graph)
MAX_OBS = 90  # observações guardadas por destino e data (3 por dia x 30 dias)
NOMES_BRASIL = {"brasil", "brazil"}
PAISES = {"brasil": {"brasil", "brazil"}, "uruguai": {"uruguai", "uruguay"},
          "argentina": {"argentina"}, "chile": {"chile"}, "paraguai": {"paraguai", "paraguay"},
          "peru": {"peru"}, "colombia": {"colombia"}, "bolivia": {"bolivia"}, "equador": {"equador", "ecuador"}}


def norm(t: str) -> str:
    t = unicodedata.normalize("NFD", t or "")
    return "".join(ch for ch in t if not unicodedata.combining(ch)).strip().lower()


TODOS_DESTINOS: list[dict] = CFG["destinos"]
for _d in TODOS_DESTINOS:
    _d["id"] = _d["aeroportos"][0]  # identificador estável do destino: o 1º aeroporto
    _d["_nomes"] = {norm(_d["nome"]), *(norm(n) for n in _d.get("outros_nomes", []))}
    _d["_paises"] = PAISES.get(norm(_d.get("pais", "")), {norm(_d.get("pais", ""))})

ORIGEM = ORIGEM_NOME = ""
DADOS = ESTADO = Path()
DESTINOS: list[dict] = []


def usar_origem(codigo: str):
    """Escolhe a cidade de saída: pasta de dados, estado e destinos (sem a própria cidade)."""
    global ORIGEM, ORIGEM_NOME, DADOS, ESTADO, DESTINOS
    o = next((o for o in ORIGENS if o["codigo"] == codigo.upper()), None)
    if not o:
        raise SystemExit(f"Origem {codigo} não está em config.json (origens: "
                         f"{', '.join(x['codigo'] for x in ORIGENS)})")
    ORIGEM, ORIGEM_NOME = o["codigo"], o["nome"]
    DADOS = RAIZ / "docs" / "data" / ORIGEM
    ESTADO = RAIZ / "estado" / f"{ORIGEM}.json"
    DESTINOS = [d for d in TODOS_DESTINOS if ORIGEM not in d["aeroportos"]
                and norm(d["nome"]) != norm(ORIGEM_NOME)]


usar_origem(os.environ.get("VOOS_ORIGEM") or ORIGENS[0]["codigo"])


def casar(x: dict) -> dict | None:
    """Acha, na lista de config.json, o destino de um resultado do Google (pelo aeroporto ou pelo nome)."""
    for d in DESTINOS:
        if x.get("aeroporto") and x["aeroporto"] in d["aeroportos"]:
            return d
    nome, pais = norm(x.get("nome")), norm(x.get("pais"))
    for d in DESTINOS:
        if nome in d["_nomes"] and (not pais or pais in d["_paises"]):
            return d
    return None


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- busca: Google Voos "Explorar"

def explorar(data: str, regiao_id: str) -> list[dict]:
    """Uma busca Explorar: todos os destinos da região, com o menor preço só ida na data."""
    from fli.models import Airport, ExplorePlace, ExploreSearchFilters
    from fli.models.google_flights.base import MaxStops
    from fli.search import SearchExplore

    paradas = {0: MaxStops.NON_STOP, 1: MaxStops.ONE_STOP_OR_FEWER,
               2: MaxStops.TWO_OR_FEWER_STOPS}.get(CFG.get("max_escalas", 1), MaxStops.ANY)
    filtros = ExploreSearchFilters(
        origin=Airport[ORIGEM], destination=ExplorePlace(mid=regiao_id),
        departure_date=data, stops=paradas,
    )
    res = SearchExplore().search(filtros, currency="BRL", language="pt-BR", country="BR")
    return [x for x in (normalizar(d, data) for d in res.destinations) if x]


def normalizar(d, data: str) -> dict | None:
    """Converte um destino do Explorar no formato do coletor (ou None se não serve)."""
    if d.price is None or d.price <= 0:
        return None
    if (d.currency or "BRL").upper() != "BRL":
        return None
    nome = (d.name or "").strip()
    if not nome or d.destination_airport == ORIGEM or nome.lower() == ORIGEM_NOME.lower():
        return None
    return {
        "data": data, "id": d.mid, "nome": nome, "pais": (d.country or "").strip(),
        "aeroporto": d.destination_airport, "preco": int(round(d.price)),
        "cia": d.airline_name or d.airline, "escalas": d.stops, "duracao_min": d.duration_minutes,
    }


def pausa():
    a, b = CFG.get("pausa_segundos", [1.0, 2.5])
    time.sleep(random.uniform(a, b))


NOMES_CIA = {"G3": "GOL", "AD": "Azul", "LA": "LATAM", "JJ": "LATAM", "AR": "Aerolíneas Argentinas",
             "H2": "Sky", "JA": "JetSMART", "UC": "LATAM", "XL": "LATAM"}


def paradas():
    from fli.models.google_flights.base import MaxStops
    return {0: MaxStops.NON_STOP, 1: MaxStops.ONE_STOP_OR_FEWER,
            2: MaxStops.TWO_OR_FEWER_STOPS}.get(CFG.get("max_escalas", 1), MaxStops.ANY)


def buscar_rota(data: str, dest: dict) -> dict | None:
    """Busca direta RAO → destino numa data (todos os aeroportos do destino de uma vez)."""
    from fli.models import Airport, FlightSearchFilters, FlightSegment, PassengerInfo
    from fli.models.google_flights.base import SeatType, SortBy, TripType
    from fli.search import SearchFlights

    chegadas = [[Airport[a], 0] for a in dest["aeroportos"] if a in Airport.__members__]
    filtros = FlightSearchFilters(
        trip_type=TripType.ONE_WAY, passenger_info=PassengerInfo(adults=1),
        flight_segments=[FlightSegment(departure_airport=[[Airport[ORIGEM], 0]],
                                       arrival_airport=chegadas, travel_date=data)],
        stops=paradas(), seat_type=SeatType.ECONOMY, sort_by=SortBy.CHEAPEST,
    )
    voos = SearchFlights().search(filtros, currency="BRL", language="pt-BR", country="BR") or []
    voos = [f for f in voos if not isinstance(f, tuple) and f.price and (f.currency or "BRL").upper() == "BRL"]
    if not voos:
        return None
    f = min(voos, key=lambda f: f.price)
    cod = f.legs[0].airline.name.lstrip("_")
    return {
        "data": data, "id": dest["id"], "nome": dest["nome"], "pais": dest.get("pais", ""),
        "grupo": dest["grupo"], "aeroporto": f.legs[-1].arrival_airport.name.lstrip("_"),
        "preco": int(round(f.price)), "cia": NOMES_CIA.get(cod, f.legs[0].airline.value),
        "escalas": f.stops, "duracao_min": f.duration,
    }


def buscado_em(data: str, did: str, pasta: Path | None = None) -> str:
    """Quando o par data × destino foi conferido com sucesso pela última vez ("" se nunca)."""
    doc = ler_json((pasta or DADOS / "precos") / f"{data}.json", None) or {}
    if "conferidos" in doc:
        return doc["conferidos"].get(did, "")
    return doc.get("ultima_busca") or ""  # arquivo antigo: a data inteira era buscada de uma vez


ULTIMA_COLETA: dict = {}  # números da última coleta, mostrados no painel


def pares_foco(hoje: dt.date) -> list[tuple[str, dict]]:
    """Pares data × destino dos focos (ex.: João Pessoa de 15 a 31/03), a partir de hoje."""
    pares = []
    for f in CFG.get("focos", []):
        dest = next((d for d in DESTINOS if d["id"] == f["destino"]), None)
        if not dest:
            continue
        dia = max(dt.date.fromisoformat(f["inicio"]), hoje)
        fim = dt.date.fromisoformat(f["fim"])
        while dia <= fim:
            pares.append((dia.isoformat(), dest))
            dia += dt.timedelta(days=1)
    return pares


def coletar(datas: list[str], foco: list[tuple[str, dict]] | None = None
            ) -> tuple[list[dict], list[dict], dict[str, set]]:
    """Busca as datas e devolve (achados, falhas, buscados = {data: {ids buscados}}).

    O Google recusa boa parte das consultas vindas do GitHub, e recusa por fases. Por isso:
    0º os focos (ex.: João Pessoa em março), rota por rota, todas as datas em toda execução;
    1º o Explorar (uma consulta por data e região traz vários destinos de uma vez), até
       explorar_fracao do prazo ou 20 recusas seguidas;
    2º a busca direta, rota por rota, começando pelos pares data × destino buscados há mais
       tempo, para que as execuções do dia se revezem e cubram os próximos dias.
    Na busca direta, a cada 8 recusas seguidas há uma pausa de 60 s; depois de 4 pausas sem
    nenhum acerto, ela para. Cada par é marcado como buscado só quando a consulta funcionou:
    preço de destino cuja consulta foi recusada continua valendo, e não aparece riscado como
    se tivesse sumido. Tudo dentro de tempo_max_min, para caber no limite do GitHub.
    """
    inicio = time.monotonic()
    prazo = CFG.get("tempo_max_min", 38) * 60
    decorrido = lambda: time.monotonic() - inicio  # noqa: E731
    achados: dict[tuple, dict] = {}
    buscados: dict[str, set] = {}
    foco = foco or []

    def guardar(x: dict):
        k = (x["data"], x["id"])
        if k not in achados or x["preco"] < achados[k]["preco"]:
            achados[k] = x

    def marcar(data: str, ids):
        buscados.setdefault(data, set()).update(ids)

    def direta(pares, limite: float, pular_vazios: bool, ate: float | None = None) -> tuple[int, int]:
        """Busca rota por rota até `ate` segundos; devolve (consultas feitas, consultas com preço)."""
        ate = prazo if ate is None else ate
        feitas = com_preco = erros = pausas = 0
        vazios: dict[str, int] = {}
        for data, d in pares:
            if feitas >= limite or decorrido() > ate:
                break
            if pular_vazios and vazios.get(d["id"], 0) >= 8:  # 8 buscas seguidas sem voo
                continue
            feitas += 1
            try:
                x = buscar_rota(data, d)
            except Exception as e:  # noqa: BLE001
                erros += 1
                log(f"Busca direta falhou {data} {d['nome']}: {str(e)[:120]}")
                if erros >= 8:
                    pausas += 1
                    if pausas > 4:
                        log("Busca direta recusada em todas as tentativas; parando.")
                        break
                    log(f"8 recusas seguidas; pausa de 60 s ({pausas}/4)")
                    time.sleep(60)
                    erros = 0
                else:
                    pausa()
                continue
            erros = pausas = 0
            marcar(data, [d["id"]])
            if x:
                guardar(x)
                com_preco += 1
                vazios[d["id"]] = 0
            else:
                vazios[d["id"]] = vazios.get(d["id"], 0) + 1
            pausa()
        return feitas, com_preco

    # 0. Focos: todas as datas, toda execução (são poucas e são as que mais importam)
    feitas_foco, com_preco_foco = direta(foco, float("inf"), pular_vazios=False)
    foco_ok = sum(1 for data, d in foco if d["id"] in buscados.get(data, ()))
    if foco:
        log(f"Focos: {foco_ok} de {len(foco)} datas conferidas, {com_preco_foco} com preço")

    # 1. Explorar
    ordem_datas = sorted(datas, key=lambda d: (min(buscado_em(d, x["id"]) for x in DESTINOS), random.random()))
    pendentes = [(d, nome, rid) for d in ordem_datas for nome, rid in REGIOES.items()]
    seguidas = ok_explorar = tentou_explorar = 0
    for data, nome, rid in pendentes:
        if decorrido() > prazo * CFG.get("explorar_fracao", 0.5):
            break
        tentou_explorar += 1
        try:
            for x in explorar(data, rid):
                d = casar(x)
                if d:
                    guardar({**x, "id": d["id"], "nome": d["nome"], "pais": d.get("pais", ""),
                             "grupo": d["grupo"]})
                    marcar(data, [d["id"]])  # só o que veio; o resto a busca direta confere
            seguidas, ok_explorar = 0, ok_explorar + 1
        except Exception as e:  # noqa: BLE001
            seguidas += 1
            log(f"Explorar falhou {data} {nome}: {str(e)[:120]}")
            if seguidas >= 20:
                log("Explorar recusado 20 vezes seguidas; seguindo com a busca direta.")
                break
        pausa()
    log(f"Explorar: {ok_explorar} consultas com resultado, {sum(1 for d in datas if d in buscados)} de "
        f"{len(datas)} datas em {int(decorrido())} s")

    # 2. Busca direta, rota por rota, para o que faltou
    pares = [(data, d) for data in datas for d in DESTINOS if d["id"] not in buscados.get(data, ())]
    # Mais antigos primeiro; entre os empatados (ex.: nunca buscados), ordem aleatória, para que
    # um destino sem voo nos primeiros dias não seja dado como "sem voo" na execução inteira.
    pares.sort(key=lambda p: (buscado_em(p[0], p[1]["id"]), random.random()))
    falta_foco = lambda: [(dt_, x) for dt_, x in foco if x["id"] not in buscados.get(dt_, ())]  # noqa: E731
    # Se algum foco foi recusado, guarda os últimos 5 minutos para tentar de novo no fim:
    # o Google recusa por fases, e o mesmo pedido costuma passar minutos depois.
    reserva = 300 if falta_foco() else 0
    feitas, com_preco = direta(pares, CFG.get("max_consultas_extras", 250), pular_vazios=True,
                               ate=prazo - reserva)

    # 3. Focos que o Google recusou no começo: mais uma tentativa
    if falta_foco():
        f2, c2 = direta(falta_foco(), float("inf"), pular_vazios=False)
        feitas_foco += f2
        foco_ok = sum(1 for data, d in foco if d["id"] in buscados.get(data, ()))
        log(f"Focos, 2ª tentativa: {foco_ok} de {len(foco)} datas conferidas, {c2} com preço")
    pares_ok = sum(len(buscados.get(d, ())) for d in datas)
    ULTIMA_COLETA.update(pares=pares_ok, total=len(datas) * len(DESTINOS), precos=len(achados),
                         consultas=feitas + tentou_explorar + feitas_foco, segundos=int(decorrido()),
                         foco={"pares": foco_ok, "total": len(foco)})
    log(f"Busca direta: {feitas} consultas, {com_preco} com preço. Total: {pares_ok} de "
        f"{len(datas) * len(DESTINOS)} pares data × destino buscados em {int(decorrido())} s")
    falhas = [{"data": d} for d in datas if d not in buscados]
    return sorted(achados.values(), key=lambda x: (x["data"], x["preco"])), falhas, buscados


# --------------------------------------------------------------------------- histórico de preços

def adicionar_obs(obs: list, quando: str, preco: int):
    if obs and obs[-1][0] == quando:
        obs[-1][1] = preco
    else:
        obs.append([quando, preco])
    del obs[:-MAX_OBS]


def registrar_precos(achados: list[dict], buscados: dict[str, set], quando: str, pasta: Path):
    """Grava, por data de voo, o preço de cada destino nesta busca.

    buscados = {data: {ids}}: os pares cuja consulta funcionou (com ou sem voo). "conferidos"
    guarda quando cada destino foi conferido pela última vez; o preço só aparece riscado se
    o destino foi conferido depois do último preço visto e o voo não apareceu.
    """
    if not isinstance(buscados, dict):  # lista de datas: todos os destinos delas foram buscados
        buscados = {d: {x["id"] for x in DESTINOS} for d in buscados}
    pasta.mkdir(parents=True, exist_ok=True)
    for data, ids in buscados.items():
        arq = pasta / f"{data}.json"
        doc = ler_json(arq, None) or {"data": data, "destinos": {}, "conferidos": {}}
        if "conferidos" not in doc:  # arquivo antigo: a data inteira era buscada de uma vez
            doc["conferidos"] = {k: doc.get("ultima_busca") for k in doc["destinos"]}
        for x in achados:
            if x["data"] != data:
                continue
            d = doc["destinos"].setdefault(x["id"], {"obs": []})
            d.update(nome=x["nome"], pais=x["pais"], grupo=x["grupo"], aeroporto=x["aeroporto"],
                     cia=x["cia"], escalas=x["escalas"])
            adicionar_obs(d["obs"], quando, x["preco"])
        for did in ids:
            doc["conferidos"][did] = quando
        doc["ultima_busca"] = quando
        gravar_json(arq, doc)
    if buscados:
        limite = (dt.date.fromisoformat(min(buscados)) - dt.timedelta(days=30)).isoformat()
        for velho in pasta.glob("*.json"):
            if velho.stem < limite:
                velho.unlink()


# --------------------------------------------------------------------------- e-mail

def painel_url() -> str:
    if os.environ.get("PAINEL_URL"):
        return os.environ["PAINEL_URL"]
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        dono, nome = repo.split("/", 1)
        return f"https://{dono.lower()}.github.io/{nome}/"
    return ""


def brl(v) -> str:
    return "—" if v is None else "R$ " + f"{v:,}".replace(",", ".")


def dia_curto(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    return ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"][d.weekday()] + d.strftime(" %d/%m")


def destino_txt(x: dict) -> str:
    pais = f', {x["pais"]}' if x.get("pais") and x["pais"].lower() not in NOMES_BRASIL else ""
    aero = f' ({x["aeroporto"]})' if x.get("aeroporto") else ""
    return f'{x["nome"]}{pais}{aero}'


def descr(x: dict) -> str:
    e = x.get("escalas")
    esc = "direto" if e == 0 else "1 conexão" if e == 1 else f"{e} conexões" if e else ""
    partes = [dia_curto(x["data"]), destino_txt(x), x.get("cia") or "", esc]
    return " · ".join(p for p in partes if p)


def link_google(x: dict) -> str:
    alvo = x.get("aeroporto") or x["nome"]
    q = f'Flights from {ORIGEM} to {alvo} on {x["data"]} one way'
    return "https://www.google.com/travel/flights?" + urllib.parse.urlencode(
        {"q": q, "hl": "pt-BR", "curr": "BRL", "gl": "BR"})


def lista_html(itens: list[dict]) -> str:
    linhas = "".join(
        f'<tr><td style="padding:4px 8px">{html.escape(descr(i))}</td>'
        f'<td style="padding:4px 8px;text-align:right;white-space:nowrap"><b>{brl(i["preco"])}</b></td>'
        f'<td style="padding:4px 8px"><a href="{html.escape(link_google(i))}">Comprar</a></td></tr>'
        for i in itens)
    return f'<table style="border-collapse:collapse;font:14px system-ui,sans-serif">{linhas}</table>'


def enviar_email(assunto: str, corpo_html: str, corpo_txt: str) -> bool:
    usuario = os.environ.get("EMAIL_REMETENTE")
    senha = os.environ.get("EMAIL_SENHA_APP")
    destino = os.environ.get("EMAIL_DESTINO") or usuario
    if not (usuario and senha):
        log(f"E-mail não configurado; não enviado: {assunto}")
        return False
    host = os.environ.get("EMAIL_SMTP_HOST") or "smtp.gmail.com"
    porta = int(os.environ.get("EMAIL_SMTP_PORTA") or 465)
    msg = EmailMessage()
    msg["Subject"] = assunto
    msg["From"] = f"Voos RAO <{usuario}>"
    msg["To"] = destino
    msg.set_content(corpo_txt)
    msg.add_alternative(corpo_html, subtype="html")
    ctx = ssl.create_default_context()
    if porta == 465:
        with smtplib.SMTP_SSL(host, porta, context=ctx, timeout=60) as s:
            s.login(usuario, senha)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, porta, timeout=60) as s:
            s.starttls(context=ctx)
            s.login(usuario, senha)
            s.send_message(msg)
    log(f"E-mail enviado: {assunto}")
    return True


def chave_alerta(x: dict) -> str:
    return f'{x["data"]}|{x["id"]}'


def novas_ofertas(achados: list[dict], estado: dict) -> list[dict]:
    """Passagens abaixo do limite de e-mail ainda não avisadas (ou que baixaram desde o aviso)."""
    avisados = estado.setdefault("avisados", {})
    return sorted((x for x in achados if x["preco"] < CFG["limite_email"]
                   and x["preco"] < avisados.get(chave_alerta(x), 10**9)),
                  key=lambda x: (x["preco"], x["data"]))


def marcar_avisados(itens: list[dict], estado: dict):
    for x in itens:
        estado.setdefault("avisados", {})[chave_alerta(x)] = x["preco"]


def melhores_semanas(painel: dict) -> list[dict]:
    """Menor preço de cada semana (só preços que apareceram na última busca da data)."""
    saida = []
    dias = painel["dias"]
    for n in range(0, len(dias), 7):
        semana = dias[n:n + 7]
        melhor = None
        for d in semana:
            for k, c in (painel["precos"].get(d) or {}).items():
                if c["ok"] and (melhor is None or c["p"] < melhor["preco"]):
                    info = painel["destinos"].get(k, {})
                    melhor = {"data": d, "preco": c["p"], "nome": info.get("nome", k),
                              "pais": info.get("pais", ""), "aeroporto": c.get("a")}
        saida.append({"inicio": semana[0], "fim": semana[-1], "melhor": melhor})
    return saida


def resumo_email(painel: dict, achados: list[dict], ofertas: list[dict]) -> tuple[str, str, str]:
    semana1 = set(painel["dias"][:7])
    da_semana = [x for x in achados if x["data"] in semana1]
    baratos = sorted((x for x in da_semana if x["preco"] < CFG["limite_painel"]), key=lambda x: x["preco"])
    menor = min(achados, key=lambda x: x["preco"]) if achados else None
    hoje = dt.date.fromisoformat(painel["hoje"]).strftime("%d/%m")
    assunto = (f'Voos de RAO · {hoje}: {len(baratos)} opções abaixo de {brl(CFG["limite_painel"])} '
               f'nos próximos 7 dias' + (f' · menor em 4 semanas {brl(menor["preco"])}' if menor else ""))
    url = painel_url()

    def linha_semana(n: int, s: dict) -> str:
        ini = dt.date.fromisoformat(s["inicio"]).strftime("%d/%m")
        fim = dt.date.fromisoformat(s["fim"]).strftime("%d/%m")
        m = s["melhor"]
        if not m:
            return f"Semana {n} ({ini} a {fim}): sem preço"
        return f'Semana {n} ({ini} a {fim}): {brl(m["preco"])} · {destino_txt(m)} · {dia_curto(m["data"])}'

    semanas = [linha_semana(n + 1, s) for n, s in enumerate(melhores_semanas(painel))]
    h_of = (f"<h3 style='font:600 15px system-ui;color:#b3261e'>Abaixo de {brl(CFG['limite_email'])}</h3>"
            + lista_html(ofertas[:20])) if ofertas else ""
    corpo_html = (
        "<div style='font:14px system-ui,sans-serif'>"
        f"<p>Voos saindo de {html.escape(ORIGEM_NOME)} ({ORIGEM}) para os seus {len(DESTINOS)} destinos, "
        "só ida, 1 adulto.</p>"
        f"{h_of}"
        "<h3 style='font:600 15px system-ui'>Mais barato de cada semana</h3><ul>"
        + "".join(f"<li>{html.escape(x)}</li>" for x in semanas) + "</ul>"
        f"<h3 style='font:600 15px system-ui'>Abaixo de {brl(CFG['limite_painel'])} nos próximos 7 dias</h3>"
        + (lista_html(baratos[:15]) if baratos else "<p>Nenhuma opção abaixo do limite.</p>")
        + (f"<p><a href='{html.escape(url)}'>Abrir o painel</a></p>" if url else "")
        + "<p style='color:#666;font-size:12px'>Fonte: Google Voos. Preços mudam a todo momento; "
          "confira antes de comprar.</p></div>")
    corpo_txt = (
        f"Voos saindo de {ORIGEM} (só ida, 1 adulto)\n\n"
        + (f"Abaixo de {brl(CFG['limite_email'])}:\n"
           + "\n".join(f"  {descr(x)} — {brl(x['preco'])}" for x in ofertas[:20]) + "\n\n" if ofertas else "")
        + "Mais barato de cada semana\n" + "\n".join("  " + x for x in semanas)
        + f"\n\nAbaixo de {brl(CFG['limite_painel'])} nos próximos 7 dias:\n"
        + ("\n".join(f"  {descr(x)} — {brl(x['preco'])}" for x in baratos[:15]) or "  nenhuma opção")
        + (f"\n\nPainel: {url}" if url else ""))
    return assunto, corpo_html, corpo_txt


def email_ofertas(ofertas: list[dict]) -> tuple[str, str, str]:
    x = ofertas[0]
    extra = f" e mais {len(ofertas) - 1}" if len(ofertas) > 1 else ""
    assunto = (f'Passagem abaixo de {brl(CFG["limite_email"])} saindo de {ORIGEM}: '
               f'{brl(x["preco"])} para {x["nome"]} em {dia_curto(x["data"])}{extra}')
    url = painel_url()
    corpo_html = (f"<div style='font:14px system-ui,sans-serif'><p>Novas passagens abaixo de "
                  f"{brl(CFG['limite_email'])} por pessoa (só ida):</p>{lista_html(ofertas[:30])}"
                  + (f"<p><a href='{html.escape(url)}'>Abrir o painel</a></p>" if url else "") + "</div>")
    corpo_txt = "\n".join(f"{descr(o)} — {brl(o['preco'])}\n  {link_google(o)}" for o in ofertas[:30]) \
        + (f"\n\nPainel: {url}" if url else "")
    return assunto, corpo_html, corpo_txt


# --------------------------------------------------------------------------- painel

def ler_json(arq: Path, padrao):
    try:
        return json.loads(arq.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return padrao


def gravar_json(arq: Path, obj):
    arq.parent.mkdir(parents=True, exist_ok=True)
    arq.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def publicar(achados, falhas, buscados, agora: dt.datetime, pasta: Path, exemplo=False,
             execucao: dict | None = None) -> dict:
    """Grava o histórico desta busca e monta o latest.json que o painel lê.

    execucao: números desta busca (pares conferidos, preços, consultas), guardados em
    execucoes.json para o painel mostrar como foram as últimas buscas.
    """
    hoje = agora.date()
    dias = [(hoje + dt.timedelta(days=d)).isoformat() for d in range(CFG["dias_a_frente"])]
    quando = agora.strftime("%Y-%m-%dT%H:%M")
    registrar_precos(achados, buscados, quando, pasta / "precos")
    destinos = {d["id"]: {"nome": d["nome"], "pais": d.get("pais", ""), "grupo": d["grupo"]} for d in DESTINOS}

    def celula(doc: dict, k: str, completa=False) -> dict | None:
        # p = preço atual, i = 1ª busca, q = busca anterior, v = quando foi visto,
        # ok = apareceu na última vez que o destino foi conferido nessa data,
        # a = aeroporto do preço atual (para o link de compra); nos focos, c = companhia
        # e e = conexões
        x = doc["destinos"].get(k) or {}
        if not x.get("obs"):
            return None
        obs = x["obs"]
        conf = doc.get("conferidos") or {}
        c = {"p": obs[-1][1], "i": obs[0][1], "q": obs[-2][1] if len(obs) > 1 else None,
             "v": obs[-1][0], "ok": obs[-1][0] == conf.get(k, doc.get("ultima_busca")),
             "a": x.get("aeroporto")}
        if completa:
            c.update({"c": x.get("cia"), "e": x.get("escalas")})
        return c

    precos: dict[str, dict] = {}
    for d in dias:
        doc = ler_json(pasta / "precos" / f"{d}.json", None)
        if not doc:
            continue
        precos[d] = {k: c for k in doc["destinos"] if k in destinos and (c := celula(doc, k))}

    # Focos: um destino num período (ex.: João Pessoa de 15 a 31/03), dia a dia
    focos = []
    for f in CFG.get("focos", []):
        if f["destino"] not in destinos:
            continue
        dias_f, p_f, conferido, serie = [], {}, "", {}
        dia = max(dt.date.fromisoformat(f["inicio"]), hoje)
        while dia <= dt.date.fromisoformat(f["fim"]):
            iso = dia.isoformat()
            dias_f.append(iso)
            doc = ler_json(pasta / "precos" / f"{iso}.json", None)
            if doc:
                if (c := celula(doc, f["destino"], completa=True)):
                    p_f[iso] = c
                for t, v in (doc["destinos"].get(f["destino"]) or {}).get("obs", []):
                    serie[t] = min(v, serie.get(t, v))
                conferido = max(conferido, (doc.get("conferidos") or {}).get(f["destino"], ""))
            dia += dt.timedelta(days=1)
        focos.append({"id": f["destino"], "nome": destinos[f["destino"]]["nome"],
                      "titulo": f.get("titulo", ""), "inicio": f["inicio"], "fim": f["fim"],
                      "dias": dias_f, "precos": p_f, "conferido": conferido,
                      # menor preço do período em cada busca, para ver a tendência
                      "serie": [list(x) for x in sorted(serie.items())[-45:]]})

    # Cobertura: pares data × destino dos próximos dias conferidos nas últimas 24 h
    desde = (agora - dt.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M")
    frescos = sum(1 for d in dias for x in DESTINOS if buscado_em(d, x["id"], pasta / "precos") >= desde)

    historico = ler_json(pasta / "execucoes.json", [])
    if execucao is not None:
        historico = [h for h in historico if h.get("quando") != quando] + [{"quando": quando, **execucao}]
        historico = historico[-12:]
        gravar_json(pasta / "execucoes.json", historico)

    painel = {
        "gerado_em": quando, "hoje": hoje.isoformat(), "exemplo": exemplo,
        "fonte": "Dados de exemplo (fictícios)" if exemplo else "Google Voos",
        "origem": ORIGEM, "origem_nome": ORIGEM_NOME,
        "origens": [{"codigo": o["codigo"], "nome": o["nome"]} for o in ORIGENS],
        "grupos": list(dict.fromkeys(d["grupo"] for d in DESTINOS)),
        "limite_painel": CFG["limite_painel"], "limite_alerta": CFG["limite_email"],
        "limite_email": CFG["limite_email"],
        "horarios_coleta": CFG.get("horarios_coleta", []),
        "dias": dias, "destinos": destinos, "precos": precos,
        "falhas": falhas, "total_datas": len(dias), "focos": focos,
        "janelas": CFG.get("janelas", [7, 15, 30]),
        "cobertura": {"frescos_24h": frescos, "total": len(dias) * len(DESTINOS)},
        "execucoes": historico,
    }
    gravar_json(pasta / "latest.json", painel)
    return painel


# --------------------------------------------------------------------------- principal

def migrar_dados_antigos():
    """Antes havia uma só saída, com os dados direto em docs/data: passam para docs/data/<1ª origem>."""
    if ORIGEM != ORIGENS[0]["codigo"]:
        return
    velho = RAIZ / "docs" / "data"
    if (velho / "precos").is_dir() and not (DADOS / "precos").exists():
        DADOS.mkdir(parents=True, exist_ok=True)
        for nome in ("precos", "execucoes.json", "latest.json"):
            if (velho / nome).exists():
                (velho / nome).rename(DADOS / nome)
        log(f"Dados antigos movidos para {DADOS.relative_to(RAIZ)}")
    est = RAIZ / "estado" / "estado.json"
    if est.exists() and not ESTADO.exists():
        est.rename(ESTADO)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sem-email", action="store_true")
    ap.add_argument("--forcar-resumo", action="store_true")
    ap.add_argument("--origem", help="código da cidade de saída (padrão: a 1ª de config.json)")
    args = ap.parse_args()
    if args.origem:
        usar_origem(args.origem)
    migrar_dados_antigos()
    gravar_json(RAIZ / "docs" / "data" / "origens.json",
                [{"codigo": o["codigo"], "nome": o["nome"]} for o in ORIGENS])

    agora = dt.datetime.now(TZ)
    hoje = agora.date()
    estado = ler_json(ESTADO, {})
    datas = [(hoje + dt.timedelta(days=d)).isoformat() for d in range(CFG["dias_a_frente"])]

    log(f"Buscando {len(datas)} datas x {len(REGIOES)} regiões a partir de {ORIGEM} "
        f"({len(DESTINOS)} destinos na lista)…")
    achados, falhas, buscados = coletar(datas, pares_foco(hoje))
    log(f"{len(achados)} preços (destino x data); {len(falhas)} datas sem busca")

    # Publica sempre, mesmo sem nenhum resultado: o painel mostra como foi cada busca.
    painel = publicar(achados, falhas, buscados, agora, DADOS, execucao=dict(ULTIMA_COLETA))

    # E-mail é opcional (config "email": true). Por padrão os alertas ficam só no painel.
    if CFG.get("email") and not args.sem_email and achados:
        estado["avisados"] = {k: v for k, v in estado.get("avisados", {}).items() if k[:10] >= hoje.isoformat()}
        ofertas = novas_ofertas(achados, estado)
        resumo_devido = args.forcar_resumo or (
            agora.hour >= CFG.get("hora_resumo", 7) - 1 and estado.get("resumo_em") != hoje.isoformat())
        if resumo_devido:
            if enviar_email(*resumo_email(painel, achados, ofertas)):
                estado["resumo_em"] = hoje.isoformat()
                marcar_avisados(ofertas, estado)
        elif ofertas:
            if enviar_email(*email_ofertas(ofertas)):
                marcar_avisados(ofertas, estado)

    estado["ultima_busca"] = painel["gerado_em"]
    gravar_json(ESTADO, estado)


if __name__ == "__main__":
    main()
