"""Registro prospettico dei giudizi (proposta claude-1-4, sessione 2026-12-14).

Congela oggi una configurazione (parametri, allocazione, costi, aliquote, universo, data di partenza) e, a ogni
aggiornamento, misura sui soli prezzi successivi alla data di partenza il differenziale cumulato dell'attivo contro il
passivo con la stessa allocazione. Nessuna ottimizzazione è possibile: i criteri sono nel registro con la loro impronta e
ogni modifica successiva viene annotata (data, motivo) e azzera il conteggio dei mesi.

Soglia di decisione fissata in anticipo: almeno MESI_MIN mesi di dati fuori campione e porta statistica (estremo inferiore
del differenziale annuo > 0, livello ALPHA, bootstrap a blocchi di fa_verifica). Prima di allora l'esito è «in corso».
Il registro non contiene dati personali: solo parametri del motore e date.

Uso:
  python fa_prospettico.py --cache bt_cache.json.gz --registro registro_prospettico.json --profile profilo.json --congela
  python fa_prospettico.py --cache bt_cache.json.gz --registro registro_prospettico.json          # aggiorna
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date
from pathlib import Path

import fa_backtest as B
import fa_verifica as V

MESI_MIN = 24
ALPHA = 0.10


def impronta(criteri: dict) -> str:
    return hashlib.sha256(json.dumps(criteri, sort_keys=True, ensure_ascii=False, default=list).encode()).hexdigest()[:16]


def congela(parametri, obiettivo: str, rischio: str, dal: str, dati: str | None, universo: int, oggi: str | None = None) -> dict:
    criteri = dict(parametri=B.canon(parametri), obiettivo=obiettivo, rischio=rischio, dal=dal, costo=V.COSTO_BASE,
                   correzione_sopravvivenza=0.0, aliquota_azioni=B.TAX, universo_simulabile=universo,
                   mesi_minimi=MESI_MIN, alpha=ALPHA, blocco=V.BLOCCO)
    return dict(congelato=oggi or date.today().isoformat(), dati_al=dati, criteri=criteri, impronta=impronta(criteri),
                modifiche=[], misure=[])


def modifica(reg: dict, criteri_nuovi: dict, motivo: str, oggi: str | None = None) -> dict:
    """Cambiare un criterio è lecito ma si annota e riparte da zero: la prova prospettica non si rivede a posteriori."""
    if not motivo.strip():
        raise ValueError("serve il motivo della modifica")
    reg["modifiche"].append(dict(data=oggi or date.today().isoformat(), da=reg["impronta"], a=impronta(criteri_nuovi), motivo=motivo))
    reg["criteri"], reg["impronta"], reg["misure"] = criteri_nuovi, impronta(criteri_nuovi), []
    return reg


def esito(mesi: int, lb: float | None) -> str:
    if mesi < MESI_MIN or lb is None:
        return "in corso"
    return "supera" if lb > 0 else "non supera"


def aggiorna(reg: dict, mk, pp, oggi: str | None = None) -> dict:
    c = reg["criteri"]
    if impronta(c) != reg["impronta"]:
        raise ValueError("i criteri non corrispondono all'impronta congelata: usare modifica() con il motivo")
    start = next((i for i, d in enumerate(mk.days) if d >= c["dal"]), None)
    P = dict(c["parametri"], obbligazioni=tuple(c["parametri"]["obbligazioni"]))
    tgt = B.target(c["rischio"], c["obiettivo"])
    sim = ref = None
    # in avanti non c'è pregiudizio di sopravvivenza: la correzione del 3% vale solo per i collaudi sul passato
    haircut, pp.haircut = getattr(pp, "haircut", 0.0), 0.0
    if start is not None:
        sim = B.simulate(pp, P, tgt, start=start, cost=c["costo"])
        ref = B.simulate(pp, B.PASSIVE, tgt, start=start, cost=c["costo"])
    pp.haircut = haircut
    if sim is None or ref is None:
        misura = dict(data=mk.days[-1], mesi=0, differenziale_cum=None, diff_annuo=None, estremo_inf=None)
    else:
        n = min(len(sim["v"]), len(ref["v"]))
        mesi = int(n / 21)
        cum = float(sim["v"][n - 1] / sim["v"][0] / (ref["v"][n - 1] / ref["v"][0]) - 1)
        lb, media = V.bootstrap_lb(V.differenziali(sim, ref), c["alpha"], min(c["blocco"], max(21, n // 4)), 2000) if n > 60 else (None, None)
        misura = dict(data=mk.days[-1], mesi=mesi, differenziale_cum=round(cum * 100, 2),
                      diff_annuo=None if media is None else round(media * 100, 2), estremo_inf=None if lb is None else round(lb * 100, 2))
    misura["esito"] = esito(misura["mesi"], None if misura["estremo_inf"] is None else misura["estremo_inf"])
    reg["misure"] = [m for m in reg["misure"] if m["data"] != misura["data"]] + [misura]
    return reg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--registro", type=Path, required=True)
    ap.add_argument("--profile", type=Path)
    ap.add_argument("--congela", action="store_true")
    a = ap.parse_args()
    data, mk, pp, _ = V.prepara(a.cache)
    if a.congela:
        if a.registro.exists():
            raise SystemExit("registro già esistente: usare modifica() per cambiare i criteri")
        prof = json.loads(a.profile.read_text(encoding="utf-8"))
        P = dict(prof["parametri_attivi"])
        reg = congela(P, prof.get("obiettivo") or "crescita", prof.get("rischio", "medio"), mk.days[-1], data.get("scaricato"), len(mk.tickers))
    else:
        reg = json.loads(a.registro.read_text(encoding="utf-8"))
    reg = aggiorna(reg, mk, pp)
    a.registro.write_text(json.dumps(reg, ensure_ascii=False, indent=1, default=list), encoding="utf-8")
    print(reg["impronta"], reg["misure"][-1])


if __name__ == "__main__":
    main()
