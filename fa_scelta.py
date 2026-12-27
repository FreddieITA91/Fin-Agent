"""Scelta automatica delle impostazioni attive: ogni mese il motore punta alla combinazione che ha reso di più.

A parità di allocazione del profilo (il rischio lo decide il titolare, non questo modulo) confronta poche impostazioni:
quota e numero dei satelliti, frequenza di revisione, e il passivo puro. Regole fissate prima di vedere i risultati:

1. Rendimento netto: imposte a ogni vendita e finali, scarto dello 0,1% e commissione fissa per ordine sul capitale reale.
2. Quattro prove (intero periodo e dal 2019; con azioni singole corrette per la sopravvivenza e con soli ETF), ciascuna media
   di 12 mesi di partenza diversi, come differenza annua dal passivo ribilanciato una volta l'anno.
3. Punteggio = metà media delle quattro prove + metà prova peggiore, poi mediato con le impostazioni vicine: vince chi va
   bene ovunque, non chi ha un picco isolato.
4. Escluso chi ha un ribasso massimo medio peggiore di quello del passivo di oltre RIBASSO punti in una prova.
5. Si cambia solo se il candidato batte l'impostazione in uso di almeno MARGINE punti E supera contro di essa la stessa
   porta statistica che fa_verifica usa contro il passivo (bootstrap a blocchi sui rendimenti giornalieri appaiati,
   4 prove su 4, livello ALPHA corretto per il numero di alternative provate). Il margine da solo non basta: nel
   dicembre 2026 gli intervalli all'80% della differenza tra due impostazioni vicine erano larghi da 0,3 a 4 punti
   l'anno, molto più dei 0,2 punti del margine, e il cambio sarebbe stato deciso dal rumore.
6. Poi CONFERME mesi di fila. Le conferme proteggono da un dato sbagliato in un mese, non sono prove indipendenti:
   ogni mese la storia cresce di circa 21 sedute su oltre 4.000, e il risultato del mese dopo è quasi lo stesso.

È una stima, non una garanzia: la porta statistica di fa_verifica resta il giudizio severo sul vantaggio dell'attivo.
Il risultato va in taratura/scelta.json dello stato; il consulente lo usa se il profilo ha «scelta_automatica»: true.

Uso: python fa_scelta.py --cache bt_cache.json.gz --state ../stato
"""
from __future__ import annotations

import argparse
import itertools
import json
from datetime import date
from pathlib import Path

import numpy as np

import fa_backtest as B
import fa_verifica as V

GRIGLIA = dict(satelliti=[0.0, 0.1, 0.2, 0.3], n=[4, 8], ribilancia=[63, 126, 252])
CHIAVI = tuple(GRIGLIA)
PARTENZE, MARGINE, CONFERME, RIBASSO = 12, 0.20, 3, 3.0


def norma(P) -> dict:
    """Solo le chiavi scelte qui; senza satelliti il loro numero non conta."""
    p = {k: P[k] for k in CHIAVI}
    if not p["satelliti"]:
        p["n"] = GRIGLIA["n"][0]
    return p


def chiave(P) -> str:
    return json.dumps(norma(P), sort_keys=True)


def vicini(P):
    for k, vals in GRIGLIA.items():
        if P[k] not in vals:
            continue
        i = vals.index(P[k])
        for j in (i - 1, i + 1):
            if 0 <= j < len(vals):
                yield norma(dict(P, **{k: vals[j]}))


def misura(mk, pp, pp_etf, base, tgt, capitale, extra=()):
    """Punteggio di ogni impostazione della griglia (più quelle in `extra`, per esempio quella in uso)."""
    fisso = 1.0 / max(1000.0, capitale)
    rif = dict(B.PASSIVE, obbligazioni=base["obbligazioni"], ribilancia=252)
    combos = {chiave(p): norma(p) for p in [dict(zip(GRIGLIA, v)) for v in itertools.product(*GRIGLIA.values())] + list(extra)}

    def netto(p, P, start):
        s = B.simulate(p, P, tgt, start=start, ordine=fisso)
        v = s["v"]
        dd = float((v / np.maximum.accumulate(v) - 1).min())
        return (v[-1] * (1 - s["latenti"])) ** (252 / (len(v) - 1)) - 1, dd
    prove = []
    for nome, etf, dal in V.PROVE:
        p = pp_etf if etf else pp
        starts = [d for d in pp.dates if dal is None or mk.days[d] >= dal][:PARTENZE]
        prove.append((nome, p, starts, [netto(p, rif, s) for s in starts]))
    out = {}
    for k, c in combos.items():
        P = dict(base, **c) if c["satelliti"] else dict(rif, ribilancia=c["ribilancia"])
        r = {}
        for nome, p, starts, ref in prove:
            x = [netto(p, P, s) for s in starts]
            r[nome] = dict(diff=round(100 * float(np.mean([a[0] - b[0] for a, b in zip(x, ref)])), 3),
                           ribasso=round(100 * float(np.mean([b[1] - a[1] for a, b in zip(x, ref)])), 2))  # punti in più del passivo
        d = [v["diff"] for v in r.values()]
        out[k] = dict(parametri=c, prove=r, grezzo=round(0.5 * float(np.mean(d)) + 0.5 * min(d), 3),
                      ammessa=all(v["ribasso"] <= RIBASSO for v in r.values()))
    for x in out.values():
        nb = [out[chiave(q)]["grezzo"] for q in vicini(x["parametri"]) if chiave(q) in out]
        x["punteggio"] = round(0.5 * x["grezzo"] + 0.5 * float(np.mean(nb)), 3) if nb else x["grezzo"]
    return out


def prova_cambio(mk, pp, pp_etf, base, tgt, capitale, uso, cand, q):
    """Porta statistica del candidato contro l'impostazione in uso (non contro il passivo): stesse quattro prove di
    fa_verifica, una partenza per prova, rendimenti giornalieri appaiati, quantile q. Passa con 4 prove su 4."""
    fisso = 1.0 / max(1000.0, capitale)
    rif = dict(B.PASSIVE, obbligazioni=base["obbligazioni"], ribilancia=252)

    def P(c):
        return dict(base, **c) if c["satelliti"] else dict(rif, ribilancia=c["ribilancia"])

    def dd(v):
        return float((v / np.maximum.accumulate(v) - 1).min())
    prove = {}
    for nome, etf, dal in V.PROVE:
        p = pp_etf if etf else pp
        start = next(d for d in p.dates if dal is None or mk.days[d] >= dal)
        a, b = B.simulate(p, P(cand), tgt, start=start, ordine=fisso), B.simulate(p, P(uso), tgt, start=start, ordine=fisso)
        prove[nome] = V.esito_prova(a, b, dict(dd=dd(a["v"])), dict(dd=dd(b["v"])), q)
    return dict(passa=all(x["passa"] for x in prove.values()), prove=prove, quantile=q)


def decidi(ris: dict, prima: dict | None, in_uso: dict, oggi: str, porta=None) -> dict:
    """Applica le regole di cambio. `prima` = scelta.json precedente; `in_uso` = impostazione attuale se non c'è ancora;
    `porta(parametri)` = porta statistica del candidato contro l'impostazione in uso (prova_cambio). Senza porta nessun
    candidato è accettato, tranne quando l'impostazione in uso non è più ammessa (ribasso troppo ampio)."""
    prima = prima or {}
    uso = norma(prima.get("in_uso") or in_uso)
    ok = [x for x in ris.values() if x["ammessa"]]
    ora = ris[chiave(uso)]
    sopra = sorted([x for x in ok if chiave(x["parametri"]) != chiave(uso) and x["punteggio"] - ora["punteggio"] >= MARGINE],
                   key=lambda x: -x["punteggio"])
    provate, best = [], None
    for x in sopra:
        esito = porta(x["parametri"]) if porta else dict(passa=False)
        provate.append(dict(parametri=x["parametri"], vantaggio=round(x["punteggio"] - ora["punteggio"], 3), **esito))
        if esito["passa"]:
            best = x
            break
    passata = best is not None
    if best is None:  # nessuna passa la porta: si riporta comunque il vantaggio della migliore
        best = max(ok, key=lambda x: x["punteggio"]) if ok else ora
    vantaggio = round(best["punteggio"] - ora["punteggio"], 3)
    accettato = chiave(best["parametri"]) != chiave(uso) and (passata or not ora["ammessa"])
    storia = list(prima.get("storia") or [])
    cand, conferme = None, 0
    if accettato:
        cand = best["parametri"]
        stesso = prima.get("candidato") and chiave(prima["candidato"]) == chiave(cand)
        ripetuta = (prima.get("generato") or "")[:7] == oggi[:7]  # due tarature nello stesso mese contano una volta
        conferme = (prima.get("conferme") or 0) + (0 if ripetuta else 1) if stesso else 1
        if conferme >= CONFERME:
            storia.append(dict(d=oggi, da=uso, a=cand, vantaggio=vantaggio))
            uso, cand, conferme = cand, None, 0
    return dict(generato=oggi, in_uso=uso, candidato=cand, conferme=conferme, conferme_richieste=CONFERME, margine=MARGINE,
                vantaggio=vantaggio, storia=storia, porta_cambio=provate,
                classifica=sorted(ris.values(), key=lambda x: (not x["ammessa"], -x["punteggio"])))


def capitale_di(state: Path) -> float:
    try:
        r = json.loads((state / "storico" / "valore.jsonl").read_text(encoding="utf-8").strip().splitlines()[-1])
        return float(r["titoli"]) + float(r.get("liquidita") or 0)
    except (OSError, ValueError, KeyError, IndexError):
        return 10000.0


def run(cache: Path, state: Path, oggi=None) -> dict:
    prof = json.loads((state / "config" / "profilo.json").read_text(encoding="utf-8"))
    attivi = dict(prof["parametri_attivi"], obbligazioni=tuple(prof["parametri_attivi"]["obbligazioni"]))
    path = state / "taratura" / "scelta.json"
    prima = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    _, mk, pp, pp_etf = V.prepara(cache)
    tgt = B.target(prof.get("rischio", "medio"), prof.get("obiettivo") or "crescita", prof.get("allocazione_obiettivo"))
    uso = norma((prima or {}).get("in_uso") or attivi)
    ris = misura(mk, pp, pp_etf, attivi, tgt, capitale_di(state), [uso])
    q = V.ALPHA / max(1, len(ris) - 1)  # correzione per il numero di alternative messe a confronto
    cap = capitale_di(state)
    out = decidi(ris, prima, uso, oggi or date.today().isoformat(),
                 porta=lambda c: prova_cambio(mk, pp, pp_etf, attivi, tgt, cap, uso, c, q))
    out.update(dati_dal=mk.days[mk.start], dati_al=mk.days[-1])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--state", type=Path, required=True)
    a = ap.parse_args()
    r = run(a.cache, a.state)
    print(json.dumps({k: r[k] for k in ("in_uso", "candidato", "conferme", "vantaggio")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
