"""Portafoglio: valore in euro, risultati, pesi, esposizioni, rischio e piano di ribilanciamento."""
from __future__ import annotations

import math
from bisect import bisect_right

from fa_compare import FAMILY, MACRO  # noqa: F401

FX = {"USD": "EURUSD=X", "CHF": "EURCHF=X", "DKK": "EURDKK=X", "SEK": "EURSEK=X", "GBP": "EURGBP=X",
      "GBp": "EURGBP=X"}


def fx_rate(series, ccy, day=None):
    """Unità di valuta per 1 euro alla data (o all'ultima disponibile)."""
    if ccy in (None, "EUR"):
        return 1.0
    s = series.get(FX.get(ccy, ""))
    if not s:
        return None
    i = len(s["p"]) - 1 if day is None else bisect_right(s["d"], day) - 1
    if i < 0:
        return None
    rate = s["p"][i]
    return rate * 100 if ccy == "GBp" else rate


def to_eur(value, ccy, series, day=None):
    r = fx_rate(series, ccy, day)
    return value / r if r else None


# orizzonti dell'andamento in sedute: giorno, settimana, mese, trimestre, semestre, anno
HORIZONS = (("g", 1), ("s", 5), ("m", 21), ("t", 63), ("x", 126), ("a", 252))


def performance(s, series):
    """Variazioni in euro (prezzi rettificati) sugli orizzonti di HORIZONS."""
    cc, dd, ccy = s.get("c") or s["p"], s.get("d") or [], s.get("valuta") or "EUR"
    perf = {}
    for lab, k in HORIZONS:
        # la quotazione recente senza storico ha solo il giorno, senza date: vale il cambio più recente
        if len(cc) > k and len(dd) > k and (dd[-1 - k] or k == 1):
            a0 = to_eur(cc[-1 - k], ccy, series, dd[-1 - k])
            a1 = to_eur(cc[-1], ccy, series)
            perf[lab] = round(a1 / a0 - 1, 4) if a0 and a1 else None
    return perf


def sparkline(s, series, intraday=None):
    """Dati dei grafici in riga, in euro: c = ultime 253 chiusure; g = ultima seduta, preceduta dalla chiusura del
    giorno prima (solo se i prezzi infragiornalieri sono della stessa seduta dell'ultima chiusura)."""
    cc, dd, ccy = s.get("c") or s["p"], s.get("d") or [], s.get("valuta") or "EUR"
    short = lambda v: float(f"{v:.5g}")
    if len(cc) < 2 or len(dd) != len(cc) or not all(dd[-2:]):
        return None
    n = len(cc)
    eur = [to_eur(cc[i], ccy, series, dd[i]) for i in range(max(0, n - 253), n - 1)] + [to_eur(cc[-1], ccy, series)]
    if any(v is None for v in eur):
        return None
    out = dict(c=[short(v) for v in eur])
    day = (intraday or {}).get(dd[-1]) or []
    if len(day) >= 4:
        r0, r1 = cc[-2] / eur[-2], cc[-1] / eur[-1]  # unità di valuta per euro, dalla chiusura precedente all'ultima
        pts = [*day, cc[-1]]
        out["g"] = [short(eur[-2])] + [short(v / (r0 + (r1 - r0) * (i + 1) / len(pts))) for i, v in enumerate(pts)]
    return out


def analyze(portfolio, series, meta, judgments, profile, target, quotes=None):
    positions = []
    total = cash = float(portfolio.get("liquidita_eur") or 0)
    gaps = []
    for p in portfolio.get("posizioni", []):
        t = p["ticker"]
        s = series.get(t)
        m = meta.get(t, {})
        qt = (quotes or {}).get(t) or {}
        if not s and qt.get("regularMarketPrice"):  # quotazione recente (es. IPO): storico troppo breve per l'analisi
            px0 = float(qt["regularMarketPrice"])
            prev0 = qt.get("regularMarketPreviousClose") or px0
            s = {"p": [float(prev0), px0], "d": [None, None], "valuta": qt.get("currency")}
            gaps.append(f"{t}: storico troppo breve, valutato all'ultimo prezzo senza analisi")
        if not s:
            gaps.append(f"{t}: prezzo non disponibile")
            continue
        ccy = s.get("valuta") or p.get("valuta") or "EUR"
        px = s["p"][-1]
        q = float(p["quantita"])
        val = to_eur(px * q, ccy, series)
        prev = to_eur(s["p"][-2] * q, ccy, series, s["d"][-2]) if len(s["p"]) > 1 else None
        cost_ccy = float(p.get("prezzo_medio") or 0) * q
        cost = to_eur(cost_ccy, ccy, series, p.get("data_acquisto")) if cost_ccy else None
        if p.get("prezzo_medio_eur"):  # prezzo medio in euro come lo mostra il broker (cambi già inclusi)
            cost = float(p["prezzo_medio_eur"]) * q
        if val is None:
            gaps.append(f"{t}: cambio {ccy} non disponibile")
            continue
        total += val
        perf = performance(dict(s, valuta=ccy), series)
        j = judgments.get(t, {})
        positions.append(dict(t=t, nome=m.get("nome") or p.get("nome") or t, classe=m.get("classe", "n.d."),
                              macro=MACRO.get(m.get("classe"), "Alternativi"), area=m.get("area", ""),
                              settore=m.get("settore", ""), valuta=ccy, quantita=q, prezzo=px,
                              prezzo_medio=p.get("prezzo_medio"), prezzo_medio_eur=p.get("prezzo_medio_eur"), dividendi_eur=p.get("dividendi_eur"), valore=round(val, 2),
                              var_giorno=round(val - prev, 2) if prev else None,
                              andamento=perf,
                              costo=round(cost, 2) if cost else None,
                              risultato=round(val - cost, 2) if cost else None,
                              risultato_pct=round(val / cost - 1, 4) if cost else None,
                              risultato_valuta_locale=round(px / float(p["prezzo_medio"]) - 1, 4) if p.get("prezzo_medio") else None,
                              giudizio=j.get("giudizio"), punteggio=j.get("punteggio"), salute=j.get("salute"),
                              data_acquisto=p.get("data_acquisto"), note=p.get("note", "")))
    for pos in positions:
        pos["peso"] = round(pos["valore"] / total, 4) if total else None
    alloc = {}
    for pos in positions:
        alloc[pos["macro"]] = alloc.get(pos["macro"], 0) + pos["valore"]
    alloc["Liquidità e monetario"] = alloc.get("Liquidità e monetario", 0) + cash

    def group(key):
        g = {}
        for pos in positions:
            g[pos[key] or "n.d."] = g.get(pos[key] or "n.d.", 0) + pos["valore"]
        return {k: round(v / total, 4) for k, v in sorted(g.items(), key=lambda x: -x[1])} if total else {}

    drift = []
    for k in sorted(set(target) | set(alloc)):
        cur = 100 * alloc.get(k, 0) / total if total else 0
        tgt = target.get(k, 0.0)
        drift.append(dict(classe=k, attuale=round(cur, 1), obiettivo=tgt, scarto=round(cur - tgt, 1),
                          importo=round((tgt - cur) / 100 * total, 2)))
    risk = portfolio_risk(positions, series, total)
    weights = sorted((p["peso"] or 0 for p in positions), reverse=True)
    hhi = sum(w * w for w in weights)
    out = dict(totale=round(total, 2), liquidita=round(cash, 2), posizioni=positions,
               var_giorno=round(sum(p["var_giorno"] or 0 for p in positions), 2),
               risultato=round(sum(p["risultato"] or 0 for p in positions), 2),
               costo=round(sum(p["costo"] or 0 for p in positions if p["costo"]), 2),
               allocazione=drift, per_area=group("area"), per_settore=group("settore"), per_valuta=group("valuta"),
               concentrazione=dict(prima=weights[0] if weights else None, n_effettivo=round(1 / hhi, 1) if hhi else None),
               rischio=risk, gap=gaps)
    return out


def portfolio_risk(positions, series, total):
    """Volatilità e ribasso massimo annui del portafoglio attuale (pesi costanti, rendimenti in valuta locale)."""
    if not positions or not total:
        return None
    rets = {}
    for p in positions:
        s = series.get(p["t"])
        if not s or len(s["d"]) < 60:  # quotazione troppo recente: esclusa dalla stima del rischio
            continue
        d, c = s["d"][-253:], s["c"][-253:]
        rets[p["t"]] = {d[i]: c[i] / c[i - 1] - 1 for i in range(1, len(c))}
    days = sorted(set.intersection(*(set(r) for r in rets.values()))) if rets else []
    if len(days) < 60:
        return None
    w = {p["t"]: p["valore"] / total for p in positions}
    port = [sum(w[t] * rets[t][d] for t in rets) for d in days]
    mu = sum(port) / len(port)
    sd = math.sqrt(sum((x - mu) ** 2 for x in port) / len(port)) * math.sqrt(252)
    eq, peak, mdd = 1.0, 1.0, 0.0
    for x in port:
        eq *= 1 + x
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    # coppie molto correlate
    pairs = []
    ts = list(rets)
    for i in range(len(ts)):
        for j in range(i + 1, len(ts)):
            a = [rets[ts[i]][d] for d in days]
            b = [rets[ts[j]][d] for d in days]
            ma, mb = sum(a) / len(a), sum(b) / len(b)
            cov = sum((x - ma) * (y - mb) for x, y in zip(a, b))
            va = sum((x - ma) ** 2 for x in a)
            vb = sum((y - mb) ** 2 for y in b)
            if va > 0 and vb > 0:
                r = cov / math.sqrt(va * vb)
                if r > 0.8:
                    pairs.append(dict(a=ts[i], b=ts[j], correlazione=round(r, 2)))
    var95 = sorted(port)[int(0.05 * len(port))]
    return dict(volatilita=round(sd, 4), dd_max_1a=round(mdd, 4), rendimento_1a=round(eq - 1, 4),
                var95_giornaliero=round(var95, 4), var95_eur=round(var95 * total, 2),
                coppie_correlate=sorted(pairs, key=lambda p: -p["correlazione"])[:8], sedute=len(days))
