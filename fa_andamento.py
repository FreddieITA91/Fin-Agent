"""Andamento del portafoglio: valore dei titoli e costo di carico giorno per giorno.

Due fonti, in quest'ordine:
1. la ricostruzione dalle operazioni di Trade Republic (config/carico.json -> "storia": quantità e costo per ISIN
   dopo ogni giorno con operazioni), valorizzata con i prezzi storici in euro delle serie del ciclo;
2. il registro giornaliero storico/valore.jsonl che ogni ciclo aggiorna (valore dei titoli, liquidità, costo),
   per i giorni dopo l'ultima operazione importata o quando la ricostruzione manca.
La liquidità non entra nella ricostruzione (versamenti e prelievi non si ricavano in modo affidabile): il grafico
confronta il valore dei titoli con quanto sono costati, e la differenza è il guadagno o la perdita latente.
Un titolo venduto senza quotazioni nelle serie del ciclo resta fuori sia dal valore sia dal costo, e si dichiara.

Rendimento (indice base 100, "time-weighted" come per i fondi): ogni giorno conta solo la variazione dei prezzi
dei titoli che avevi il giorno prima, così acquisti e vendite non lo spostano. Nei giorni presi dal registro dei
cicli il flusso si stima con la variazione del costo di carico. Accanto, lo stesso indice per un ETF di confronto.
"""
from __future__ import annotations

import json
from bisect import bisect_right
from datetime import date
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


def serie(carico: dict, isin_ticker: dict, prices: dict, log: list, max_points=600, bench=None) -> dict:
    """carico: config/carico.json; isin_ticker: {ISIN: ticker}; prices: {ticker: {giorno: prezzo in euro}};
    log: righe di storico/valore.jsonl; bench: (ticker, nome, {giorno: prezzo}) dell'ETF di confronto.
    Restituisce dict(punti=[[giorno, valore, costo, indice, indice_confronto]], eventi=[[giorno, delta_costo]], ...)
    oppure None."""
    storia = (carico or {}).get("storia") or []
    pts, esclusi, rets = [], {}, {}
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
        # scala dei prezzi: le serie sono rettificate per frazionamenti e raggruppamenti successivi, le quantità
        # storiche no (es. un raggruppamento 10:1 dopo la vendita gonfierebbe il valore di 10 volte). Il primo giorno
        # in cui un titolo compare, il prezzo pagato (costo / quantità) dice la scala: se differisce dalla quotazione
        # più di 2,5 volte si corregge l'intera serie di quel titolo.
        scale = {}
        for d, comp in storia:
            for isin, (q, cost) in comp.items():
                t = isin_ticker.get(isin)
                if isin in scale or not t or not q:
                    continue
                p0 = px(t, d)
                if p0:
                    f = cost / q / p0
                    scale[isin] = f if (f > 2.5 or f < 0.4) else 1.0
        px0 = px

        def px(t, day, isin=None):  # noqa: F811
            p = px0(t, day)
            return p * scale.get(isin, 1.0) if p is not None else None
        prev = None
        for day in days:
            comp = storia[bisect_right(ev_days, day) - 1][1]
            if prev:  # rendimento del giorno con la composizione del giorno prima
                a = b = 0.0
                for isin, (q, _) in storia[bisect_right(ev_days, prev) - 1][1].items():
                    t = isin_ticker.get(isin)
                    p0, p1 = (px(t, prev, isin), px(t, day, isin)) if t else (None, None)
                    if p0 and p1:
                        a += q * p0
                        b += q * p1
                if a > 0:
                    rets[day] = b / a - 1
            prev = day
            v = c = 0.0
            for isin, (q, cost) in comp.items():
                t = isin_ticker.get(isin)
                p = px(t, day, isin) if t else None
                if p is None:
                    esclusi[isin] = t or isin
                    continue
                v += q * p
                c += cost
            if c > 0:
                pts.append([day, round(v, 2), round(c, 2)])
    last = pts[-1][0] if pts else ""
    from_log = False
    for r in sorted(log or [], key=lambda r: r.get("d", "")):
        if r.get("d", "") > last and r.get("titoli"):
            # solo tra due righe del registro: il passaggio dalla ricostruzione al registro cambia il perimetro
            # (il registro conta anche i titoli senza quotazioni storiche) e non è un rendimento
            if from_log and pts[-1][1] and pts[-1][2] is not None and r.get("costo") is not None:
                rets[r["d"]] = (r["titoli"] - (r["costo"] - pts[-1][2])) / pts[-1][1] - 1
            pts.append([r["d"], r["titoli"], r.get("costo")])
            from_log = True
    # si parte dall'inizio dell'investimento continuo: un buco di più di 90 giorni senza titoli valorizzati
    # (es. qualche operazione di prova anni prima) taglia tutto ciò che viene prima, confronto compreso
    for i in range(len(pts) - 1, 0, -1):
        if (date.fromisoformat(pts[i][0]) - date.fromisoformat(pts[i - 1][0])).days > 90:
            pts = pts[i:]
            break
    if len(pts) < 2:
        return None
    idx = 100.0
    bp = bench[2] if bench else {}
    bd = sorted(bp)
    b0 = None
    for p in pts:
        idx *= 1 + (rets.get(p[0], 0.0) if p is not pts[0] else 0.0)
        k = bisect_right(bd, p[0]) - 1
        bv = bp[bd[k]] if k >= 0 else None
        if bv and b0 is None:
            b0 = bv
        p += [round(idx, 3), round(100 * bv / b0, 3) if bv and b0 else None]
    eventi = []
    for i, (d, comp) in enumerate(storia):
        c0 = sum(c for _, c in storia[i - 1][1].values()) if i else 0.0
        dc = sum(c for _, c in comp.values()) - c0
        if abs(dc) >= 1 and d >= pts[0][0]:
            eventi.append([d, round(dc, 2)])
    if len(pts) > max_points:  # alleggerisce la pagina: un punto ogni k giorni, l'ultimo sempre
        k = -(-len(pts) // max_points)
        pts = pts[::k] + ([pts[-1]] if (len(pts) - 1) % k else [])
    return dict(punti=pts, eventi=eventi, confronto=(dict(t=bench[0], nome=bench[1]) if bench and bp else None), fonte=("operazioni importate" if storia else "registro dei cicli") + (" e registro dei cicli" if storia and last and pts[-1][0] > last else ""),
                dal=pts[0][0], ricostruito_fino_al=last or None, esclusi=sorted(set(esclusi.values())),
                liquidita=(log[-1].get("liquidita") if log else None))


# confronto: lo stesso passivo dello stress test (fa_backtest) con i pesi dell'allocazione del profilo
MIX = {"Azioni": ["SWDA.MI", "VWCE.DE"], "Obbligazioni": ["SEGA.MI", "IEAC.MI"],
       "Materie prime e oro": ["SGLD.MI", "PHAU.MI"], "Liquidità e monetario": ["XEON.MI"]}


def mix_index(alloc: dict, prices: dict, start: str = "") -> tuple | None:
    """alloc: {classe: percentuale}; prices: {ticker: {giorno: prezzo in euro}}. Indice (base 100) del portafoglio
    passivo ribilanciato all'inizio di ogni mese. Restituisce (nome, {giorno: valore}) oppure None."""
    legs = {}
    for cls, w in alloc.items():
        t = next((t for t in MIX.get(cls, []) if prices.get(t)), None)
        if w and t:
            legs[t] = legs.get(t, 0) + w / 100
        elif w and cls != "Liquidità e monetario":
            return None
    tot = sum(legs.values())
    if not legs or tot <= 0:
        return None
    legs = {t: w / tot for t, w in legs.items()}
    first = max(min(prices[t]) for t in legs)
    days = sorted({d for t in legs for d in prices[t] if d >= max(first, start)})
    last = {}
    for t in legs:  # ultimo prezzo noto fino al primo giorno
        ds = [d for d in prices[t] if d <= days[0]] if days else []
        last[t] = prices[t][max(ds)] if ds else None
    out, val, units, month = {}, 100.0, {}, None
    for d in days:
        for t in legs:
            if d in prices[t]:
                last[t] = prices[t][d]
        if any(v is None for v in last.values()):
            continue
        if units:
            val = sum(units[t] * last[t] for t in legs)
        if d[:7] != month:  # ribilanciamento mensile
            units = {t: val * w / last[t] for t, w in legs.items()}
            month = d[:7]
        out[d] = round(val, 4)
    short = {"Azioni": "azioni mondo", "Obbligazioni": "obbligazioni", "Materie prime e oro": "oro", "Liquidità e monetario": "monetario"}
    name = "Mix del profilo: " + ", ".join(f"{alloc[c]:.0f}% {short.get(c, c.lower())}" for c in alloc if alloc[c])
    return name, out
