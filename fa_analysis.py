"""Motore di analisi: indicatori tecnici, rischio, fondamentali, notizie e punteggi di salute/opportunità.

I punteggi tecnici usano solo prezzi fino alla data considerata: la stessa funzione serve per il
collaudo storico (fa_decision.calibrate) e per l'analisi di oggi, così il collaudo non vede il futuro.
"""
from __future__ import annotations

import math
import re
from bisect import bisect_right
from datetime import datetime, timezone
from statistics import median, pstdev

TRADING_YEAR = 252


def clamp(x, lo=0.0, hi=100.0):
    return max(lo, min(hi, x))


def ret(c, n):
    return c[-1] / c[-1 - n] - 1 if len(c) > n and c[-1 - n] > 0 else None


def sma(c, n):
    return sum(c[-n:]) / n if len(c) >= n else None


def log_returns(c):
    return [math.log(b / a) for a, b in zip(c, c[1:]) if a > 0 and b > 0]


def vol(c, n):
    r = log_returns(c[-(n + 1):])
    return pstdev(r) * math.sqrt(TRADING_YEAR) if len(r) >= max(10, n // 2) else None


def downside_vol(c, n):
    r = [x for x in log_returns(c[-(n + 1):]) if x < 0]
    if len(r) < 5:
        return None
    return math.sqrt(sum(x * x for x in r) / len(log_returns(c[-(n + 1):]))) * math.sqrt(TRADING_YEAR)


def max_drawdown(c):
    peak, mdd = c[0], 0.0
    for x in c:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)
    return mdd


def rsi(c, n=14):
    if len(c) < n + 2:
        return None
    # Media di Wilder su una finestra ampia per stabilità
    window = c[-(5 * n):] if len(c) > 5 * n else c
    deltas = [b - a for a, b in zip(window, window[1:])]
    g = sum(max(d, 0) for d in deltas[:n]) / n
    l_ = sum(max(-d, 0) for d in deltas[:n]) / n
    for d in deltas[n:]:
        g = (g * (n - 1) + max(d, 0)) / n
        l_ = (l_ * (n - 1) + max(-d, 0)) / n
    if l_ == 0:
        return 100.0
    return 100 - 100 / (1 + g / l_)


MIN_SEDUTE = 20       # sotto, nessuna analisi
SEDUTE_PIENE = 130    # da qui l'analisi è completa; tra 20 e 130 è parziale (titoli quotati da poco)


def tech_metrics(c):
    """Metriche e punteggio tecnico su una serie di chiusure rettificate (la più recente per ultima)."""
    if len(c) < MIN_SEDUTE:
        return None
    breve = len(c) < SEDUTE_PIENE  # quotato da poco (IPO): misure su ciò che c'è, punteggi avvicinati a 50
    v60 = vol(c, min(60, len(c) - 1)) or 0.2
    v252 = vol(c, min(252, len(c) - 1)) or v60
    s50 = sma(c, 50) or sma(c, max(5, len(c) // 2))
    s200 = sma(c, 200) if len(c) >= 200 else sma(c, len(c) // 2)
    s200_prev = (sum(c[-220:-20]) / 200) if len(c) >= 220 else None
    r21, r63, r126 = ret(c, 21), ret(c, 63), ret(c, 126)
    r252 = ret(c, 252)
    r12_1 = (c[-22] / c[-253] - 1) if len(c) > 253 else None
    hi = max(c[-252:])
    m = dict(
        prezzo=c[-1], r1s=ret(c, 5), r1m=r21, r3m=r63, r6m=r126, r12m=r252, r12_1=r12_1,
        sma50=s50, sma200=s200, vol60=v60, vol1a=v252, voldown=downside_vol(c, 126),
        dd_max_1a=max_drawdown(c[-252:]), dal_massimo=c[-1] / hi - 1, rsi14=rsi(c),
        pendenza200=(s200 / s200_prev - 1) if s200 and s200_prev else None,
    )
    scale = max(v252, 0.04)
    # Trend: distanza dalla media a 200 sedute in unità di volatilità, incrocio 50/200 e pendenza
    dev = (c[-1] / s200 - 1) / scale
    trend = 50 + 38 * math.tanh(dev / 0.6)
    trend += 7 if s50 > s200 else -7
    if m["pendenza200"] is not None:
        trend += 5 if m["pendenza200"] > 0 else -5
    trend = clamp(trend)
    # Momentum: rendimenti 12-1 e 6 mesi aggiustati per il rischio
    parts = [x for x in (r12_1, r126 * math.sqrt(2) if r126 is not None else None) if x is not None]
    mom_ra = (sum(parts) / len(parts)) / scale if parts else 0.0
    momentum = clamp(50 + 50 * math.tanh(mom_ra / 1.5))
    # Composito di forza: momentum 12-1 e distanza dalla media a 200, entrambi divisi per la volatilità.
    # È il fattore che il collaudo trasforma in percentile relativo alla famiglia (vedi fa_decision.calibrate).
    m_ra = (r12_1 if r12_1 is not None else (r126 or 0) * math.sqrt(2)) / scale
    m["composito"] = round(0.6 * m_ra + 0.4 * dev, 5)
    # Stabilità: volatilità e distanza dal massimo
    stab = clamp(100 - (v252 - 0.04) / 0.50 * 100) * 0.55 + clamp(100 + m["dal_massimo"] * 250) * 0.45
    if breve:  # poca storia, poca fiducia: si resta vicini al neutro in proporzione alle sedute disponibili
        k = len(c) / SEDUTE_PIENE
        trend, momentum, stab = (50 + (v - 50) * k for v in (trend, momentum, stab))
        m["composito"] = round(m["composito"] * k, 5)
        m["storico_breve"] = len(c)
    m.update(trend=round(trend, 1), momentum=round(momentum, 1), stabilita=round(stab, 1),
             tecnico=round(0.45 * trend + 0.55 * momentum, 1))
    return m


def align_returns(a_dates, a_close, b_dates, b_close, n=252):
    bm = dict(zip(b_dates, b_close))
    start = max(0, len(a_dates) - (n + 1))
    pairs = [(a_close[i], bm[a_dates[i]]) for i in range(start, len(a_dates)) if a_dates[i] in bm]
    ra, rb = [], []
    for (a0, b0), (a1, b1) in zip(pairs, pairs[1:]):
        ra.append(a1 / a0 - 1)
        rb.append(b1 / b0 - 1)
    return ra, rb


def beta_corr(ra, rb):
    if len(ra) < 60:
        return None, None
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb)) / len(ra)
    va = sum((x - ma) ** 2 for x in ra) / len(ra)
    vb = sum((y - mb) ** 2 for y in rb) / len(rb)
    if va <= 0 or vb <= 0:
        return None, None
    return cov / vb, cov / math.sqrt(va * vb)


def relative(a, b, dates_a, dates_b, n):
    """Rendimento relativo su n sedute rispetto al benchmark, allineando per data."""
    bm = dict(zip(dates_b, b))
    if len(a) <= n:
        return None
    d0, d1 = dates_a[-1 - n], dates_a[-1]
    if d0 not in bm or d1 not in bm:
        i0 = bisect_right(dates_b, d0) - 1
        i1 = bisect_right(dates_b, d1) - 1
        if i0 < 0 or i1 < 0:
            return None
        b0, b1 = b[i0], b[i1]
    else:
        b0, b1 = bm[d0], bm[d1]
    return (a[-1] / a[-1 - n]) / (b1 / b0) - 1


# ---------------------------------------------------------------- fondamentali

def percentile_scores(values, higher_is_better=True):
    """Percentile 0-100 per ogni chiave con valore numerico."""
    items = [(k, v) for k, v in values.items() if isinstance(v, (int, float)) and math.isfinite(v)]
    if len(items) < 3:
        return {}
    srt = sorted(v for _, v in items)
    out = {}
    for k, v in items:
        lo = bisect_right(srt, v - 1e-12)
        hi = bisect_right(srt, v)
        p = (lo + hi) / 2 / len(srt) * 100
        out[k] = p if higher_is_better else 100 - p
    return out


def fundamental_scores(equities, quotes, funds):
    """Punteggi 0-100 di valutazione, qualità, crescita, consenso e dividendo per le azioni.

    La valutazione è relativa al settore quando il settore ha almeno 5 titoli, altrimenti all'insieme.
    """
    def q(t, k):
        return (quotes.get(t) or {}).get(k)

    def f(t, k):
        return (funds.get(t) or {}).get(k)

    def pos(x):
        return x if isinstance(x, (int, float)) and math.isfinite(x) and x > 0 else None

    metrics = {
        "pe_fwd": ({t: pos(q(t, "forwardPE")) for t in equities}, False),
        "pe": ({t: pos(q(t, "trailingPE")) for t in equities}, False),
        "ev_ebitda": ({t: pos(f(t, "enterpriseToEbitda")) for t in equities}, False),
        "pb": ({t: pos(q(t, "priceToBook")) for t in equities}, False),
        "roe": ({t: f(t, "returnOnEquity") for t in equities}, True),
        "margine": ({t: f(t, "operatingMargins") for t in equities}, True),
        "debito": ({t: f(t, "debtToEquity") for t in equities}, False),
        "cresc_ricavi": ({t: f(t, "revenueGrowth") for t in equities}, True),
        "cresc_utili": ({t: f(t, "earningsGrowth") for t in equities}, True),
        "consenso": ({t: f(t, "recommendationMean") for t in equities}, False),
        "dividendo": ({t: (q(t, "dividendYield") or 0) for t in equities}, True),
    }
    upside = {}
    for t in equities:
        tgt, px, n = f(t, "targetMeanPrice"), q(t, "regularMarketPrice"), f(t, "numberOfAnalystOpinions") or 0
        if tgt and px and n >= 3:
            upside[t] = tgt / px - 1
    metrics["potenziale"] = (upside, True)

    sectors = {}
    for t, sec in equities.items():
        sectors.setdefault(sec, []).append(t)
    pct = {}
    for name, (vals, hib) in metrics.items():
        if name in ("pe_fwd", "pe", "ev_ebitda", "pb"):
            out = {}
            for sec, members in sectors.items():
                sub = {t: vals.get(t) for t in members}
                if sum(1 for v in sub.values() if v) >= 5:
                    out.update(percentile_scores(sub, hib))
            rest = {t: v for t, v in vals.items() if t not in out}
            if rest:
                glob = percentile_scores(vals, hib)
                out.update({t: glob[t] for t in rest if t in glob})
            pct[name] = out
        else:
            pct[name] = percentile_scores(vals, hib)

    def avg(t, names):
        xs = [pct[n][t] for n in names if t in pct[n]]
        return round(sum(xs) / len(xs), 1) if xs else None

    out = {}
    for t in equities:
        s = dict(valutazione=avg(t, ["pe_fwd", "pe", "ev_ebitda", "pb"]),
                 qualita=avg(t, ["roe", "margine", "debito"]),
                 crescita=avg(t, ["cresc_ricavi", "cresc_utili"]),
                 consenso=avg(t, ["consenso", "potenziale"]),
                 dividendo=avg(t, ["dividendo"]),
                 potenziale_analisti=upside.get(t))
        subs = [s[k] for k in ("valutazione", "qualita", "crescita", "consenso") if s[k] is not None]
        s["fondamentale"] = round(sum(subs) / len(subs), 1) if len(subs) >= 2 else None
        out[t] = s
    return out


# ---------------------------------------------------------------- notizie

POS = ["beat", "beats", "surge", "surges", "soar", "soars", "jump", "jumps", "rally", "rallies", "record high",
       "upgrade", "upgraded", "raises guidance", "raises outlook", "strong", "growth", "profit rises", "wins",
       "rialzo", "rialzi", "balzo", "record", "promosso", "utile in crescita", "accordo", "rebound", "rebounds",
       "outperform", "buy rating", "expands", "approval", "approved"]
NEG = ["miss", "misses", "plunge", "plunges", "slump", "slumps", "fall", "falls", "drop", "drops", "tumble",
       "downgrade", "downgraded", "cuts guidance", "cuts outlook", "weak", "loss", "lawsuit", "probe", "investigation",
       "recall", "fraud", "charged", "ribasso", "crollo", "calo", "perdita", "bocciato", "indagine", "warning",
       "selloff", "sell-off", "bankruptcy", "default", "layoffs", "tariff", "sanction", "delay", "delays"]


def _hits(text, words):
    return sum(1 for w in words if re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", text, re.I))


def news_for(ticker, name, news, now, hours=168):
    """Notizie collegate allo strumento: etichettate col ticker o che citano il nome."""
    key = re.sub(r"\b(inc|corp|s\.p\.a\.|spa|n\.v\.|se|ag|plc|holding|group|the)\b\.?", "", name, flags=re.I).strip()
    key = key.split("(")[0].strip()
    out = []
    for n in news:
        d = datetime.fromisoformat(n["data"])
        if (now - d).total_seconds() > hours * 3600:
            continue
        tagged = ticker in (n.get("tickers") or [])
        named = len(key) >= 4 and re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", n["titolo"], re.I)
        if tagged or named:
            out.append(n)
    return out


def sentiment(items):
    pos = sum(_hits(n["titolo"], POS) for n in items)
    neg = sum(_hits(n["titolo"], NEG) for n in items)
    score = (pos - neg) / (pos + neg + 2)
    return round(50 + 50 * score, 1), pos, neg


def days_until(ts, now):
    if not ts:
        return None
    try:
        d = datetime.fromtimestamp(int(ts), timezone.utc)
    except (TypeError, ValueError, OSError):
        return None
    return round((d - now).total_seconds() / 86400, 1)


def label_health(x):
    if x is None:
        return "n.d."
    return ("Ottima" if x >= 75 else "Buona" if x >= 60 else "Discreta" if x >= 45 else "Debole" if x >= 30 else "Critica")


def median_or(xs, default=None):
    xs = [x for x in xs if x is not None]
    return median(xs) if xs else default


# ------------------------------------------------------------- motore di analisi

def fund_view(q, f, fs):
    keys = dict(pe=q.get("trailingPE"), pe_fwd=q.get("forwardPE"), pb=q.get("priceToBook"),
                ev_ebitda=f.get("enterpriseToEbitda"), dividendo=q.get("dividendYield"), cap=q.get("marketCap"),
                roe=f.get("returnOnEquity"), margine_op=f.get("operatingMargins"), margine_netto=f.get("profitMargins"),
                cresc_ricavi=f.get("revenueGrowth"), cresc_utili=f.get("earningsGrowth"), debito_patrimonio=f.get("debtToEquity"),
                consenso=f.get("recommendationKey"), consenso_medio=f.get("recommendationMean"),
                analisti=f.get("numberOfAnalystOpinions"), target_medio=f.get("targetMeanPrice"),
                target_min=f.get("targetLowPrice"), target_max=f.get("targetHighPrice"),
                settore_yahoo=f.get("sector"), industria=f.get("industry"), descrizione=f.get("longBusinessSummary"),
                costo_annuo=q.get("netExpenseRatio"), patrimonio=q.get("netAssets"), max52=q.get("fiftyTwoWeekHigh"),
                min52=q.get("fiftyTwoWeekLow"), punteggi=fs or None)
    return {k: v for k, v in keys.items() if v is not None}


def run(snap, meta, bench_of, now):
    """Misure per strumento: tecnica, rischio, confronto con il benchmark, fondamentali, rendimento, notizie.

    Restituisce (schede, lacune). Nessun giudizio: le schede sono l'unico ingresso del motore decisionale.
    """
    series, quotes, funds, news = snap["serie"], snap["quote"], snap["fondamentali"], snap["notizie"]
    equities = [t for t, m in meta.items() if m["classe"] == "Azione" and t in series]
    fund_scores = fundamental_scores({t: meta[t].get("settore", "") for t in equities}, quotes, funds)
    bonds = [t for t, m in meta.items() if m["classe"] in ("ETF obbligazionario", "Monetario") and t in series]
    yields = {t: (quotes.get(t) or {}).get("dividendYield") for t in meta}
    carry = percentile_scores({t: yields.get(t) for t in bonds}, True)
    rows, gaps = {}, {}
    for t, m in meta.items():
        s = series.get(t)
        if not s:
            continue
        tm = tech_metrics(s["c"])
        if not tm:
            gaps[f"analisi {t}"] = "storico troppo breve"
            continue
        b = series.get(bench_of(t))
        rel3 = rel6 = beta = corr = None
        if b and bench_of(t) != t:
            rel3 = relative(s["c"], b["c"], s["d"], b["d"], 63)
            rel6 = relative(s["c"], b["c"], s["d"], b["d"], 126)
            beta, corr = beta_corr(*align_returns(s["d"], s["c"], b["d"], b["c"]))
        items = news_for(t, m["nome"], news, now)
        sent, npos, nneg = sentiment(items)
        q = quotes.get(t) or {}
        f = funds.get(t) or {}
        fs = fund_scores.get(t) or {}
        rows[t] = dict(tm=tm, rel3=rel3, rel6=rel6, beta=beta, corr=corr, news=items, sent=sent, npos=npos, nneg=nneg,
                       q=q, f=f, fs=fs, carry=carry.get(t), yld=yields.get(t), earn=days_until(q.get("earningsTimestamp"), now),
                       fondamentali=fund_view(q, f, fs), valuta=s.get("valuta"), prezzo=s["p"][-1], seduta=s["d"][-1],
                       bench=bench_of(t))
    return rows, gaps
