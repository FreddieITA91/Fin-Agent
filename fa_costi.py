"""Costi e rotazione del conto, e come dividere un versamento senza pagare commissioni.

1. `riepilogo`: per ogni anno ordini, volume scambiato, rotazione (vendite / capitale medio) e costi, ricostruiti dalle
   operazioni importate (config/carico.json). Le commissioni vere per anno arrivano dall'esportazione delle operazioni
   (`conto.costi_anno`, dal 27/12/2026); per le importazioni precedenti si stimano a 1 € per ordine. Lo spread
   (differenza tra prezzo di acquisto e di vendita) non compare nell'estratto: si stima allo 0,15% del volume.
   Il tetto è lo 0,5% del capitale medio l'anno: sopra, i costi si mangiano una parte visibile del rendimento.
2. `ripartisci_versamento`: un versamento si divide sugli strumenti del modello sotto il loro peso, in proporzione a
   quanto manca (si ribilancia con i soldi nuovi, senza vendere e quindi senza tasse). Si usa il piano di accumulo di
   Trade Republic, che non ha commissioni: si imposta per l'importo, si esegue alla data scelta e poi si può
   sospendere. Un ordine singolo costa invece 1 € ciascuno.
"""
from __future__ import annotations

SPREAD = 0.0015
TETTO = 0.005
PICCOLO = 250.0   # sotto questo importo 1 € di commissione pesa più dello 0,4%


def ordini_da_storia(carico: dict) -> list:
    """Un ordine per strumento e giorno, dalla composizione a fine giornata (`storia`) e dai prezzi delle operazioni.
    Le operazioni societarie (frazionamenti, quote gratuite) non hanno un prezzo nel giorno: non contano."""
    px = {i: dict(v) for i, v in (carico.get("prezzi") or {}).items()}
    splits = carico.get("frazionamenti") or {}
    prev, out = {}, []
    for day, comp in carico.get("storia") or []:
        for isin in sorted(set(prev) | set(comp)):
            q0 = (prev.get(isin) or [0, 0])[0]
            q1 = (comp.get(isin) or [0, 0])[0]
            for sd, f in splits.get(isin, []):
                if sd == day:
                    q0 *= f
            dq = q1 - q0
            p = px.get(isin, {}).get(day)
            if abs(dq) < 1e-6 or p is None:
                continue
            out.append(dict(d=day, isin=isin, tipo="acquisto" if dq > 0 else "vendita", eur=round(abs(dq) * p, 2)))
        prev = comp
    return out


def riepilogo(carico: dict, oggi=None) -> dict | None:
    storia = (carico or {}).get("storia") or []
    if not storia:
        return None
    ordini = ordini_da_storia(carico)
    conto = carico.get("conto") or {}
    veri = conto.get("costi_anno") or {}
    imposte = {}
    for v in carico.get("vendite") or []:
        imposte[v["d"][:4]] = imposte.get(v["d"][:4], 0.0) + (v.get("imposte") or 0.0)
    capitale = {}
    for day, comp in storia:
        capitale.setdefault(day[:4], []).append(sum(x[1] for x in comp.values()))
    stimate_tot = sum(1 for o in ordini if o["d"][:4] not in veri)
    vere_tot = (conto.get("costi") or {}).get("commissioni")
    # senza i costi per anno, 1 € per ordine riportato al totale vero delle commissioni (se noto)
    scala = vere_tot / stimate_tot if vere_tot and stimate_tot and not veri else 1.0
    anni = []
    for anno in sorted({o["d"][:4] for o in ordini}):
        os_ = [o for o in ordini if o["d"][:4] == anno]
        acq = sum(o["eur"] for o in os_ if o["tipo"] == "acquisto")
        ven = sum(o["eur"] for o in os_ if o["tipo"] == "vendita")
        cap = sum(capitale.get(anno, [0])) / max(1, len(capitale.get(anno, [])))
        v = veri.get(anno) or {}
        comm = v.get("commissioni") if v else None
        stimate = comm is None
        if stimate:
            comm = float(len(os_)) * scala
        spread = SPREAD * (acq + ven)
        tasse = v.get("imposte_vendite", imposte.get(anno, 0.0)) if v else imposte.get(anno, 0.0)
        tobin = v.get("tobin", 0.0) if v else 0.0
        attrito = comm + spread + tobin
        anni.append(dict(
            anno=anno, ordini=v.get("ordini", len(os_)) if v else len(os_), gratuiti=v.get("ordini_gratuiti") if v else None,
            piccoli=sum(1 for o in os_ if o["eur"] < PICCOLO), acquisti=round(acq), vendite=round(ven),
            capitale_medio=round(cap), rotazione=round(ven / cap, 2) if cap > 100 else None,
            commissioni=round(comm, 2), commissioni_stimate=stimate, spread=round(spread, 2), tobin=round(tobin, 2),
            imposte_vendite=round(tasse, 2), attrito=round(attrito, 2),
            attrito_pct=round(attrito / cap, 4) if cap > 100 else None, tetto=round(TETTO * cap, 2)))
    if not anni:
        return None
    ultimo = anni[-1]
    sopra = ultimo["attrito_pct"] is not None and ultimo["attrito_pct"] > TETTO
    return dict(anni=anni, tetto_pct=TETTO, spread_pct=SPREAD, piccolo_eur=PICCOLO, sopra_tetto=sopra,
                fino_al=carico.get("movimenti_fino_al"))


def ripartisci_versamento(picks: list, importo: float, minimo: float = 25.0) -> dict | None:
    """picks: portafoglio del modello (t, nome, ruolo, importo obiettivo, attuale). Divide `importo` sugli strumenti
    sotto il peso, in proporzione a quanto manca; se nessuno manca (o il versamento supera tutte le mancanze) il resto
    va secondo i pesi del modello. Righe sotto `minimo` € si accorpano alla riga più grande. La liquidità del modello
    resta sul conto: non serve un piano."""
    righe = [p for p in picks or [] if p.get("ruolo") != "Liquidità" and (p.get("importo") or 0) > 0]
    if not righe or importo <= 0:
        return None
    manca = {p["t"]: max(0.0, p["importo"] - (p.get("attuale") or 0.0)) for p in righe}
    tot_manca = sum(manca.values())
    quota = {}
    if tot_manca > 0:
        a = min(importo, tot_manca)
        for t, m in manca.items():
            quota[t] = a * m / tot_manca
    resto = importo - sum(quota.values())
    if resto > 0.005:
        tot = sum(p["importo"] for p in righe)
        for p in righe:
            quota[p["t"]] = quota.get(p["t"], 0.0) + resto * p["importo"] / tot
    big = max(quota, key=quota.get)
    for t in [t for t, v in quota.items() if t != big and v < minimo]:
        quota[big] += quota.pop(t)
    nomi = {p["t"]: p for p in righe}
    out = [dict(t=t, nome=nomi[t].get("nome"), ruolo=nomi[t].get("ruolo"), importo=round(v, 2), quota=round(v / importo, 4))
           for t, v in sorted(quota.items(), key=lambda kv: -kv[1]) if v >= 0.005]
    return dict(importo=round(importo, 2), righe=out, ordini_singoli=round(len(out) * 1.0, 2),
                ribilancia=tot_manca > 0)
