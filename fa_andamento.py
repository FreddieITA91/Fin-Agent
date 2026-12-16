"""Andamento del portafoglio: valore dei titoli e costo di carico giorno per giorno.

Due fonti, in quest'ordine:
1. la ricostruzione dalle operazioni di Trade Republic (config/carico.json -> "storia": quantità e costo per ISIN
   dopo ogni giorno con operazioni), valorizzata con i prezzi storici in euro delle serie del ciclo;
2. il registro giornaliero storico/valore.jsonl che ogni ciclo aggiorna (valore dei titoli, liquidità, costo),
   per i giorni dopo l'ultima operazione importata o quando la ricostruzione manca.
La liquidità non entra nella ricostruzione (versamenti e prelievi non si ricavano in modo affidabile): il grafico
confronta il valore dei titoli con quanto sono costati, e la differenza è il guadagno o la perdita latente.
Un titolo venduto senza quotazioni nelle serie del ciclo resta fuori sia dal valore sia dal costo, e si dichiara.
"""
from __future__ import annotations

import json
from bisect import bisect_right
from pathlib import Path


def log_today(state: Path, day: str, port) -> dict | None:
    """Aggiorna storico/valore.jsonl con il punto di oggi (una riga per giorno, l'ultima del giorno vince)."""
    if not port or not port.get("posizioni"):
        return None
    pos = port["posizioni"]
    costs = [p.get("costo") for p in pos]
    rec = dict(d=day, titoli=round(sum(p.get("valore") or 0 for p in pos), 2), liquidita=round(port.get("liquidita") or 0, 2),
               costo=round(sum(costs), 2) if all(c is not None for c in costs) else None)
    path = state / "storico" / "valore.jsonl"
    rows = read_log(path)
    rows = [r for r in rows if r.get("d") != day] + [rec]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in sorted(rows, key=lambda r: r["d"])), encoding="utf-8")
    return rec


def read_log(path: Path) -> list:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def serie(carico: dict, isin_ticker: dict, prices: dict, log: list, max_points=600) -> dict:
    """carico: config/carico.json; isin_ticker: {ISIN: ticker}; prices: {ticker: {giorno: prezzo in euro}};
    log: righe di storico/valore.jsonl. Restituisce dict(punti=[[giorno, valore, costo]], ...) oppure None."""
    storia = (carico or {}).get("storia") or []
    pts, esclusi = [], {}
    if storia:
        ev_days = [d for d, _ in storia]
        start = ev_days[0]
        days = sorted({d for t in set(isin_ticker.values()) for d in (prices.get(t) or {}) if d >= start})
        px_days = {t: sorted(v) for t, v in prices.items()}

        def px(t, day):
            ds = px_days.get(t)
            if not ds:
                return None
            k = bisect_right(ds, day) - 1
            return prices[t][ds[k]] if k >= 0 else None
        for day in days:
            comp = storia[bisect_right(ev_days, day) - 1][1]
            v = c = 0.0
            for isin, (q, cost) in comp.items():
                t = isin_ticker.get(isin)
                p = px(t, day) if t else None
                if p is None:
                    esclusi[isin] = t or isin
                    continue
                v += q * p
                c += cost
            if c > 0:
                pts.append([day, round(v, 2), round(c, 2)])
    last = pts[-1][0] if pts else ""
    for r in sorted(log or [], key=lambda r: r.get("d", "")):
        if r.get("d", "") > last and r.get("titoli"):
            pts.append([r["d"], r["titoli"], r.get("costo")])
    if len(pts) < 2:
        return None
    if len(pts) > max_points:  # alleggerisce la pagina: un punto ogni k giorni, l'ultimo sempre
        k = -(-len(pts) // max_points)
        pts = pts[::k] + ([pts[-1]] if (len(pts) - 1) % k else [])
    return dict(punti=pts, fonte=("operazioni importate" if storia else "registro dei cicli") + (" e registro dei cicli" if storia and last and pts[-1][0] > last else ""),
                dal=pts[0][0], ricostruito_fino_al=last or None, esclusi=sorted(set(esclusi.values())),
                liquidita=(log[-1].get("liquidita") if log else None))
