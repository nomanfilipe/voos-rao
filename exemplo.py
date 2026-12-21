#!/usr/bin/env python3
"""
Gera dados FICTÍCIOS para ver o painel sem consultar o Google Voos.
Os destinos vêm de config.json; os preços e companhias daqui são inventados.

Uso: python exemplo.py [pasta_de_saida]   (padrão: docs/data; uma subpasta por cidade de saída)
"""
import datetime as dt
import random
import sys
from pathlib import Path

import coletor as C

# Preço base inventado de cada destino de config.json (em reais).
BASE = {"GRU": 330, "VCP": 300, "GIG": 420, "CNF": 380, "VIX": 470, "CWB": 450, "FLN": 520, "POA": 560,
        "BSB": 440, "GYN": 430, "CGB": 600, "CGR": 520, "MAO": 900, "BEL": 850,
        "SSA": 560, "AJU": 600, "MCZ": 610, "REC": 620, "JPA": 640, "NAT": 650, "FOR": 680,
        "JJD": 900, "SLZ": 740, "THE": 720, "BPS": 540, "IOS": 600, "IPN": 520, "JOI": 480}
CIAS = ["GOL", "LATAM", "Azul"]


def gerar(data: dt.date, dias_ate: int, semente: str, so: str | None = None) -> list[dict]:
    iso = data.isoformat()
    saida = []
    for d in C.DESTINOS:
        if so and d["id"] != so:
            continue
        aero = d["id"]
        fixo = random.Random(f"{iso}{aero}")
        if fixo.random() < 0.06:  # sem voo nesse dia
            continue
        ruido = random.Random(f"{semente}{iso}{aero}")
        perto = 1 + 0.06 * max(0, 10 - dias_ate)
        preco = BASE.get(aero, 700) * perto * fixo.uniform(0.5, 1.3) * ruido.uniform(0.94, 1.06)
        saida.append({
            "data": iso, "id": aero, "nome": d["nome"], "pais": d.get("pais", ""), "grupo": d["grupo"],
            "aeroporto": aero, "preco": int(round(preco)), "cia": random.Random(aero).choice(CIAS),
            "escalas": 1, "duracao_min": None,
        })
    return saida


FATOR = {"RAO": 1.0, "IPN": 1.18, "JOI": 1.06}  # saídas diferentes, preços (inventados) diferentes


def main():
    raiz = Path(sys.argv[1]) if len(sys.argv) > 1 else C.RAIZ / "docs" / "data"
    agora = dt.datetime.now(C.TZ).replace(second=0, microsecond=0)
    horarios = [tuple(map(int, h.split(":"))) for h in C.CFG["horarios_coleta"]]
    execucoes = []
    for atras in range(8, -1, -1):
        dia = agora.date() - dt.timedelta(days=atras)
        for hh, mm in horarios:
            t = dt.datetime(dia.year, dia.month, dia.day, hh, mm, tzinfo=C.TZ)
            if t <= agora:
                execucoes.append(t)
    C.gravar_json(raiz / "origens.json", [{"codigo": o["codigo"], "nome": o["nome"]} for o in C.ORIGENS])
    for o in C.ORIGENS:
        C.usar_origem(o["codigo"])
        pasta = raiz / C.ORIGEM
        for n, t in enumerate(execucoes):
            datas = [t.date() + dt.timedelta(days=d) for d in range(C.CFG["dias_a_frente"])]
            isos = [d.isoformat() for d in datas]
            achados = [x for d in datas for x in gerar(d, (d - t.date()).days, t.isoformat() + C.ORIGEM)]
            buscados = {iso: {d["id"] for d in C.DESTINOS} for iso in isos}
            for data, dest in C.pares_foco(t.date()):  # focos: um destino, todas as datas
                d = dt.date.fromisoformat(data)
                achados += gerar(d, (d - t.date()).days, t.isoformat() + C.ORIGEM, so=dest["id"])
                buscados.setdefault(data, set()).add(dest["id"])
            for x in achados:
                x["preco"] = int(x["preco"] * FATOR.get(C.ORIGEM, 1.1))
            total = len(isos) * len(C.DESTINOS)
            pares = total if n % 4 else int(total * 0.6)  # de vez em quando o Google recusa parte
            execucao = {"pares": pares, "total": total, "precos": len(achados), "consultas": pares + 20,
                        "segundos": 1500}
            if n < len(execucoes) - 1:
                C.registrar_precos(achados, buscados, t.strftime("%Y-%m-%dT%H:%M"), pasta / "precos")
                hist = C.ler_json(pasta / "execucoes.json", [])
                C.gravar_json(pasta / "execucoes.json",
                              (hist + [{"quando": t.strftime("%Y-%m-%dT%H:%M"), **execucao}])[-12:])
            else:
                C.publicar(achados, [], buscados, t, pasta, exemplo=True,
                           execucao={**execucao, "foco": {"pares": 33, "total": 33}})
    print(f"Dados de exemplo gravados em {raiz} ({len(C.ORIGENS)} saídas, {len(execucoes)} buscas simuladas)")


if __name__ == "__main__":
    main()
