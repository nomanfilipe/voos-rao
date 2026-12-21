#!/usr/bin/env python3
"""
Voos saindo de Ribeirão Preto (RAO): busca no Google Voos, painel e alertas por e-mail.

Para cada dia das próximas 4 semanas, faz uma busca "Explorar" do Google Voos para cada
região de config.json (Brasil e América do Sul). Cada busca devolve dezenas de destinos com
o menor preço do dia; ficam só os destinos listados em config.json. O destino da lista que
o Explorar não trouxer numa data é buscado direto, rota por rota (até max_consultas_extras).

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
ORIGEM = CFG["origem"]
REGIOES: dict[str, str] = CFG["regioes"]  # nome da região -> id do Google (knowledge graph)
DADOS = RAIZ / "docs" / "data"
ESTADO = RAIZ / "estado" / "estado.json"
MAX_OBS = 90  # observações guardadas por destino e data (3 por dia x 28 dias = 84)
NOMES_BRASIL = {"brasil", "brazil"}
PAISES = {"brasil": {"brasil", "brazil"}, "uruguai": {"uruguai", "uruguay"},
          "argentina": {"argentina"}, "chile": {"chile"}, "paraguai": {"paraguai", "paraguay"},
          "peru": {"peru"}, "colombia": {"colombia"}, "bolivia": {"bolivia"}, "equador": {"equador", "ecuador"}}


def norm(t: str) -> str:
    t = unicodedata.normalize("NFD", t or "")
    return "".join(ch for ch in t if not unicodedata.combining(ch)).strip().lower()


DESTINOS: list[dict] = CFG["destinos"]
for _d in DESTINOS:
    _d["id"] = _d["aeroportos"][0]  # identificador estável do destino: o 1º aeroporto
    _d["_nomes"] = {norm(_d["nome"]), *(norm(n) for n in _d.get("outros_nomes", []))}
    _d["_paises"] = PAISES.get(norm(_d.get("pais", "")), {norm(_d.get("pais", ""))})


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
    if not nome or d.destination_airport == ORIGEM or nome.lower() == CFG["origem_nome"].lower():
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


def coletar(datas: list[str]) -> tuple[list[dict], list[dict], list[str]]:
    """Busca as datas e devolve (achados, falhas, datas buscadas com sucesso).

    1º o Explorar (2 consultas por data cobrem todos os destinos). Se o Google recusar o
    Explorar, ele é abandonado nesta execução. 2º a busca direta, rota por rota, para o que
    faltou: começa pelas datas buscadas há mais tempo, para que as 3 execuções do dia se
    revezem e cubram as 4 semanas. Tudo dentro de tempo_max_min, para caber no limite do GitHub.
    """
    inicio = time.monotonic()
    prazo = CFG.get("tempo_max_min", 22) * 60
    no_prazo = lambda: time.monotonic() - inicio < prazo  # noqa: E731
    achados: dict[tuple, dict] = {}
    datas_ok: set[str] = set()

    def guardar(x: dict):
        k = (x["data"], x["id"])
        if k not in achados or x["preco"] < achados[k]["preco"]:
            achados[k] = x

    # 1. Explorar
    pendentes = [(d, nome, rid) for d in datas for nome, rid in REGIOES.items()]
    random.shuffle(pendentes)  # cada execução começa por datas diferentes
    seguidas = 0
    for n, (data, nome, rid) in enumerate(pendentes):
        if not no_prazo():
            break
        try:
            for x in explorar(data, rid):
                d = casar(x)
                if d:
                    guardar({**x, "id": d["id"], "nome": d["nome"], "pais": d.get("pais", ""),
                             "grupo": d["grupo"]})
            datas_ok.add(data)
            seguidas = 0
        except Exception as e:  # noqa: BLE001
            seguidas += 1
            log(f"Explorar falhou {data} {nome}: {str(e)[:120]}")
            if seguidas >= 6:
                log("Explorar recusado 6 vezes seguidas; seguindo só com a busca direta.")
                break
        pausa()
    log(f"Explorar: {len(datas_ok)} de {len(datas)} datas com resultado")

    # 2. Busca direta, rota por rota, para o que faltou
    def ultima(data: str) -> str:
        return (ler_json(DADOS / "precos" / f"{data}.json", None) or {}).get("ultima_busca") or ""

    ordem = sorted(datas, key=lambda d: (d in datas_ok, ultima(d), d))
    limite = CFG.get("max_consultas_extras", 150)
    feitas = com_preco = erros = 0
    vazios: dict[str, int] = {}
    for data in ordem:
        faltam = [d for d in DESTINOS if (data, d["id"]) not in achados and vazios.get(d["id"], 0) < 5]
        if not faltam:
            continue
        # Uma data é buscada inteira ou não é buscada: preço de destino não buscado não pode
        # aparecer riscado como se tivesse sumido.
        if data not in datas_ok and (feitas + len(faltam) > limite or not no_prazo()):
            break
        sucesso = False
        for d in faltam:
            if data in datas_ok and (feitas >= limite or not no_prazo()):
                break
            feitas += 1
            try:
                x = buscar_rota(data, d)
                sucesso, erros = True, 0
            except Exception as e:  # noqa: BLE001
                erros += 1
                log(f"Busca direta falhou {data} {d['nome']}: {str(e)[:120]}")
                x = None
            if x:
                guardar(x)
                com_preco += 1
                vazios[d["id"]] = 0
            elif erros == 0:  # buscou e não há voo; 5 datas assim, o destino sai desta execução
                vazios[d["id"]] = vazios.get(d["id"], 0) + 1
            pausa()
            if erros >= 8:
                break
        if sucesso:
            datas_ok.add(data)
        if erros >= 8:
            log("Busca direta recusada 8 vezes seguidas; parando.")
            break
    log(f"Busca direta: {feitas} consultas, {com_preco} com preço; "
        f"{len(datas_ok)} de {len(datas)} datas buscadas em {int(time.monotonic() - inicio)} s")
    falhas = [{"data": d} for d in datas if d not in datas_ok]
    return sorted(achados.values(), key=lambda x: (x["data"], x["preco"])), falhas, sorted(datas_ok)


# --------------------------------------------------------------------------- histórico de preços

def adicionar_obs(obs: list, quando: str, preco: int):
    if obs and obs[-1][0] == quando:
        obs[-1][1] = preco
    else:
        obs.append([quando, preco])
    del obs[:-MAX_OBS]


def registrar_precos(achados: list[dict], datas: list[str], quando: str, pasta: Path):
    """Grava, por data de voo, o preço de cada destino nesta busca."""
    pasta.mkdir(parents=True, exist_ok=True)
    for data in datas:
        arq = pasta / f"{data}.json"
        doc = ler_json(arq, None) or {"data": data, "destinos": {}}
        for x in achados:
            if x["data"] != data:
                continue
            d = doc["destinos"].setdefault(x["id"], {"obs": []})
            d.update(nome=x["nome"], pais=x["pais"], grupo=x["grupo"], aeroporto=x["aeroporto"],
                     cia=x["cia"], escalas=x["escalas"])
            adicionar_obs(d["obs"], quando, x["preco"])
        doc["ultima_busca"] = quando
        gravar_json(arq, doc)
    if datas:
        limite = (dt.date.fromisoformat(min(datas)) - dt.timedelta(days=30)).isoformat()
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
        f"<p>Voos saindo de {html.escape(CFG['origem_nome'])} ({ORIGEM}) para os seus {len(DESTINOS)} destinos, "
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


def publicar(achados, falhas, datas_ok, agora: dt.datetime, pasta: Path, exemplo=False) -> dict:
    """Grava o histórico desta busca e monta o latest.json que o painel lê."""
    hoje = agora.date()
    dias = [(hoje + dt.timedelta(days=d)).isoformat() for d in range(CFG["dias_a_frente"])]
    quando = agora.strftime("%Y-%m-%dT%H:%M")
    registrar_precos(achados, datas_ok, quando, pasta / "precos")
    destinos = {d["id"]: {"nome": d["nome"], "pais": d.get("pais", ""), "grupo": d["grupo"]} for d in DESTINOS}
    precos: dict[str, dict] = {}
    for d in dias:
        doc = ler_json(pasta / "precos" / f"{d}.json", None)
        if not doc:
            continue
        ult = doc.get("ultima_busca")
        linha = {}
        for k, x in doc["destinos"].items():
            if not x.get("obs") or k not in destinos:
                continue
            # p = preço atual, i = 1ª busca, v = quando foi visto, ok = apareceu na última busca
            # da data, a = aeroporto do preço atual (para o link de compra)
            linha[k] = {"p": x["obs"][-1][1], "i": x["obs"][0][1], "v": x["obs"][-1][0],
                        "ok": x["obs"][-1][0] == ult, "a": x.get("aeroporto")}
        precos[d] = linha
    painel = {
        "gerado_em": quando, "hoje": hoje.isoformat(), "exemplo": exemplo,
        "fonte": "Dados de exemplo (fictícios)" if exemplo else "Google Voos (Explorar)",
        "origem": ORIGEM, "origem_nome": CFG["origem_nome"],
        "grupos": list(dict.fromkeys(d["grupo"] for d in DESTINOS)),
        "limite_painel": CFG["limite_painel"], "limite_email": CFG["limite_email"],
        "horarios_coleta": CFG.get("horarios_coleta", []),
        "dias": dias, "destinos": destinos, "precos": precos,
        "falhas": falhas, "total_datas": len(dias),
    }
    gravar_json(pasta / "latest.json", painel)
    return painel


# --------------------------------------------------------------------------- principal

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sem-email", action="store_true")
    ap.add_argument("--forcar-resumo", action="store_true")
    args = ap.parse_args()

    agora = dt.datetime.now(TZ)
    hoje = agora.date()
    estado = ler_json(ESTADO, {})
    datas = [(hoje + dt.timedelta(days=d)).isoformat() for d in range(CFG["dias_a_frente"])]

    log(f"Buscando {len(datas)} datas x {len(REGIOES)} regiões a partir de {ORIGEM} "
        f"({len(DESTINOS)} destinos na lista)…")
    achados, falhas, datas_ok = coletar(datas)
    log(f"{len(achados)} preços (destino x data); {len(falhas)} datas sem busca")

    if not achados:
        if not args.sem_email and estado.get("falha_avisada_em") != hoje.isoformat():
            enviar_email(f"Voos RAO: a busca de {agora:%d/%m %H:%M} não trouxe resultados",
                         "<p>Nenhuma consulta ao Google Voos funcionou nesta execução. "
                         "Veja o log em Actions no GitHub.</p>",
                         "Nenhuma consulta ao Google Voos funcionou nesta execução. Veja o log no GitHub Actions.")
            estado["falha_avisada_em"] = hoje.isoformat()
        gravar_json(ESTADO, estado)
        sys.exit(2)

    painel = publicar(achados, falhas, datas_ok, agora, DADOS)

    estado["avisados"] = {k: v for k, v in estado.get("avisados", {}).items() if k[:10] >= hoje.isoformat()}
    ofertas = novas_ofertas(achados, estado)
    resumo_devido = args.forcar_resumo or (
        agora.hour >= CFG.get("hora_resumo", 7) - 1 and estado.get("resumo_em") != hoje.isoformat())

    if not args.sem_email:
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
