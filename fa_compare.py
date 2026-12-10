"""Motore di confronto: confronta ogni strumento con i pari e con il proprio passato.

- forza relativa: percentile del composito tecnico dentro la famiglia (azionario, obbligazionario, ...);
- collaudo storico: quanto spesso, in passato, gli strumenti in ciascuna fascia di forza hanno battuto il benchmark;
- strategie: quattro regole a confronto su ogni strumento, scelta sul 60% iniziale e verificata sul resto;
- regime di mercato: segnali di propensione o avversione al rischio.

Produce solo misure: nessun giudizio di acquisto o vendita (quello spetta a fa_decision).
"""
from __future__ import annotations

import math
from bisect import bisect_left
from statistics import median

from fa_analysis import clamp, rsi, tech_metrics  # noqa: F401

FAMILY = {"ETF azionario": "azionario", "Azione": "azionario", "ETF obbligazionario": "obbligazionario",
          "Monetario": "monetario", "Materie prime": "altro", "Valute": "altro", "Cripto": "altro"}
MACRO = {"ETF azionario": "Azioni", "Azione": "Azioni", "ETF obbligazionario": "Obbligazioni",
         "Monetario": "Liquidità e monetario", "Materie prime": "Materie prime e oro",
         "Valute": "Alternativi", "Cripto": "Alternativi"}

BUCKETS = [(0, 20), (20, 40), (40, 60), (60, 80), (80, 101)]


def bucket_of(x):
    for lo, hi in BUCKETS:
        if lo <= x < hi:
            return f"{lo}-{min(hi, 100)}"
    return f"{BUCKETS[-1][0]}-100"


def _days_between(a, b):
    from datetime import date
    return abs((date.fromisoformat(b) - date.fromisoformat(a)).days)


def percentiles(values):
    """Percentile 0-100 di ciascun valore nel gruppo (media dei ranghi in caso di parità)."""
    items = sorted(values.items(), key=lambda kv: kv[1])
    n = len(items)
    out = {}
    for rank, (k, _) in enumerate(items):
        out[k] = 100.0 * (rank + 0.5) / n
    return out



# ------------------------------------------------------------- collaudo storico

def calibrate(series, meta, bench_of, calendar, step=5, min_group=8):
    """Walk-forward sul passato con la stessa regola usata oggi.

    A ogni data del calendario (una ogni `step` sedute) calcola il composito di forza di ogni strumento
    usando solo i prezzi fino a quella data, lo trasforma in percentile dentro la famiglia e misura
    cosa è successo dopo: rendimento a 20 e 60 sedute e sovraperformance del benchmark a 60 sedute.
    """
    from bisect import bisect_right
    idx_cache = {t: s["d"] for t, s in series.items()}
    acc = {}
    dates = calendar[260::step]
    for day in dates:
        groups = {}
        for t, s in series.items():
            m = meta.get(t)
            if not m:
                continue
            i = bisect_right(idx_cache[t], day) - 1
            if i < 260 or i + 20 >= len(s["c"]) or _days_between(s["d"][i], day) > 7:
                continue
            tm = tech_metrics(s["c"][:i + 1])
            if tm:
                groups.setdefault(FAMILY.get(m["classe"], "altro"), {})[t] = (tm["composito"], i)
        for fam, members in groups.items():
            if len(members) < min_group:
                continue
            pct = percentiles({t: v for t, (v, _) in members.items()})
            for t, (_, i) in members.items():
                s = series[t]
                c, d = s["c"], s["d"]
                slot = acc.setdefault((fam, bucket_of(pct[t])), {"r20": [], "r60": [], "x60": []})
                slot["r20"].append(c[i + 20] / c[i] - 1)
                if i + 60 < len(c):
                    slot["r60"].append(c[i + 60] / c[i] - 1)
                    b = series.get(bench_of(t))
                    if b and b is not s:
                        j0 = bisect_right(b["d"], d[i]) - 1
                        j1 = bisect_right(b["d"], d[i + 60]) - 1
                        if j0 >= 0 and j1 > j0:
                            slot["x60"].append((c[i + 60] / c[i]) / (b["c"][j1] / b["c"][j0]) - 1)
    table = {}
    for (fam, bk), slot in acc.items():
        row = {}
        for key in ("r20", "r60", "x60"):
            xs = sorted(slot[key])
            if len(xs) < 30:
                continue
            row[f"n_{key}"] = len(xs)
            row[f"p_{key}"] = round(sum(1 for x in xs if x > 0) / len(xs), 4)
            row[f"med_{key}"] = round(median(xs), 5)
            row[f"p10_{key}"] = round(xs[int(0.1 * (len(xs) - 1))], 5)
            row[f"p90_{key}"] = round(xs[int(0.9 * (len(xs) - 1))], 5)
        if row:
            table.setdefault(fam, {})[bk] = row
    for fam, rows in table.items():
        base = {}
        for key in ("r20", "r60", "x60"):
            n = sum(r.get(f"n_{key}", 0) for r in rows.values())
            if n:
                base[f"p_{key}"] = round(sum(r.get(f"p_{key}", 0) * r.get(f"n_{key}", 0) for r in rows.values()) / n, 4)
                base[f"n_{key}"] = n
        rows["_base"] = base
        top, bot = rows.get("80-100", {}), rows.get("0-20", {})
        if top.get("med_x60") is not None and bot.get("med_x60") is not None:
            rows["_scarto"] = dict(med_x60=round(top["med_x60"] - bot["med_x60"], 5),
                                   p_x60=round(top["p_x60"] - bot["p_x60"], 4))
    return dict(tabella=table, date=len(dates), dal=dates[0] if dates else None, al=dates[-1] if dates else None)


def lookup(cal, fam, pct):
    rows = (cal.get("tabella") or {}).get(fam) or {}
    row = rows.get(bucket_of(pct))
    if not row:
        return None
    base = rows.get("_base") or {}
    return dict(row, fascia=bucket_of(pct), base_x60=base.get("p_x60"), base_r60=base.get("p_r60"))


# ------------------------------------------------------------- strategie

def _rolling_sma(c, n):
    out, s = [None] * len(c), 0.0
    for i, x in enumerate(c):
        s += x
        if i >= n:
            s -= c[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def _rolling_rsi(c, n=14):
    out = [None] * len(c)
    if len(c) < n + 1:
        return out
    g = l_ = 0.0
    for i in range(1, n + 1):
        dlt = c[i] - c[i - 1]
        g += max(dlt, 0)
        l_ += max(-dlt, 0)
    g, l_ = g / n, l_ / n
    for i in range(n + 1, len(c)):
        dlt = c[i] - c[i - 1]
        g = (g * (n - 1) + max(dlt, 0)) / n
        l_ = (l_ * (n - 1) + max(-dlt, 0)) / n
        out[i] = 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)
    return out


def _stats(eq, expo):
    if len(eq) < 40:
        return None
    years = (len(eq) - 1) / 252
    cagr = (eq[-1] / eq[0]) ** (1 / years) - 1 if eq[0] > 0 and years > 0 else 0
    rets = [b / a - 1 for a, b in zip(eq, eq[1:])]
    mu = sum(rets) / len(rets)
    sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / len(rets)) * math.sqrt(252)
    peak, mdd = eq[0], 0.0
    for x in eq:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)
    return dict(cagr=round(cagr, 4), vol=round(sd, 4), dd_max=round(mdd, 4),
                sharpe=round(mu * 252 / sd, 2) if sd > 0 else 0.0,
                calmar=round(cagr / abs(mdd), 2) if mdd < 0 else 0.0,
                esposizione=round(sum(expo) / len(expo), 2))


def positions(c, name):
    """Esposizione 0/1 decisa a fine seduta i e applicata dalla seduta successiva."""
    n = len(c)
    pos = [0] * n
    if name == "Acquista e mantieni":
        return [1] * n
    s200 = _rolling_sma(c, 200)
    if name == "Trend (sopra la media a 200 sedute)":
        for i in range(n):
            pos[i] = 1 if s200[i] and c[i] > s200[i] else 0
        return pos
    if name == "Momentum 12-1 mesi":
        cur = 0
        for i in range(n):
            if i >= 253 and i % 21 == 0:
                cur = 1 if c[i - 21] / c[i - 252] - 1 > 0 else 0
            pos[i] = cur
        return pos
    if name == "Acquisto sui ribassi in trend":
        r = _rolling_rsi(c)
        cur, since, entry = 0, 0, 0.0
        for i in range(n):
            if cur == 0 and r[i] is not None and s200[i] and r[i] < 38 and c[i] > s200[i]:
                cur, since, entry = 1, i, c[i]
            elif cur == 1 and ((r[i] or 0) > 65 or i - since > 40 or c[i] < entry * 0.92):
                cur = 0
            pos[i] = cur
        return pos
    raise ValueError(name)


STRATEGIES = ["Acquista e mantieni", "Trend (sopra la media a 200 sedute)", "Momentum 12-1 mesi",
              "Acquisto sui ribassi in trend"]


def backtest(c, name, start, end, cost=0.001):
    pos = positions(c, name)
    eq, expo = [1.0], []
    for i in range(max(start, 1), end):
        p = pos[i - 1]
        r = c[i] / c[i - 1] - 1
        switch = cost if i >= 2 and pos[i - 1] != pos[i - 2] else 0.0
        eq.append(eq[-1] * (1 + p * r) * (1 - switch))
        expo.append(p)
    return _stats(eq, expo), pos


def choose_strategy(c, risk):
    """Sceglie la strategia sul primo 60% dello storico e ne misura la tenuta sul restante 40%."""
    if len(c) < 600:
        return None
    split = int(len(c) * 0.6)
    key = {"basso": "calmar", "medio": "sharpe", "alto": "cagr"}.get(risk, "sharpe")
    rows = []
    for name in STRATEGIES:
        ins, pos = backtest(c, name, 260, split)
        oos, _ = backtest(c, name, split, len(c))
        full, _ = backtest(c, name, 260, len(c))
        if not (ins and oos and full):
            continue
        rows.append(dict(nome=name, in_campione=ins, fuori_campione=oos, intero=full, investita_ora=bool(pos[-1])))
    if not rows:
        return None

    def merit(r):
        s = r["in_campione"]
        if key == "cagr" and s["dd_max"] < -0.55:
            return -9
        return s[key]
    best = max(rows, key=merit)
    bh = next(r for r in rows if r["nome"] == "Acquista e mantieni")
    return dict(criterio=key, scelta=best["nome"], investita_ora=best["investita_ora"], strategie=rows,
                tenuta=round(best["fuori_campione"]["cagr"] - bh["fuori_campione"]["cagr"], 4),
                tenuta_rischio=round(best["fuori_campione"]["dd_max"] - bh["fuori_campione"]["dd_max"], 4))


# ------------------------------------------------------------- regime

def regime(series, macro, equity_tickers):
    signals, score = [], 0.0

    def last(sid):
        pts = macro.get(sid) or []
        return pts[-1][1] if pts else None

    for t, label in (("SPY", "S&P 500"), ("ACWI", "Azionario mondiale")):
        s = series.get(t)
        if s and len(s["c"]) > 200:
            above = s["c"][-1] > sum(s["c"][-200:]) / 200
            score += 1 if above else -1
            signals.append((f"{label} {'sopra' if above else 'sotto'} la media a 200 sedute", 1 if above else -1))
    vix = last("VIXCLS")
    if vix is not None:
        v = 1 if vix < 17 else 0 if vix < 24 else -1 if vix < 32 else -2
        score += v
        signals.append((f"VIX a {vix:.1f}", v))
    hy = macro.get("BAMLH0A0HYM2") or []
    if len(hy) > 200:
        med = median(x for _, x in hy[-252:])
        diff = hy[-1][1] - med
        v = 1 if diff < -0.25 else -1 if diff > 0.6 else 0
        score += v
        signals.append((f"Spread high yield {hy[-1][1]:.2f} pp ({diff:+.2f} rispetto alla mediana annua)", v))
    curve = last("T10Y2Y")
    if curve is not None:
        v = -0.5 if curve < 0 else 0
        score += v
        signals.append((f"Curva USA 10a-2a {curve:+.2f} pp", v))
    above = total = 0
    for t in equity_tickers:
        s = series.get(t)
        if s and len(s["c"]) > 200:
            total += 1
            above += s["c"][-1] > sum(s["c"][-200:]) / 200
    breadth = above / total if total else None
    if breadth is not None:
        v = 1 if breadth > 0.6 else -1 if breadth < 0.4 else 0
        score += v
        signals.append((f"{100 * breadth:.0f}% delle azioni e degli ETF azionari sopra la media a 200 sedute", v))
    label = "Propenso al rischio" if score >= 2 else "Avverso al rischio" if score <= -1 else "Neutrale"
    return dict(etichetta=label, punteggio=round(score, 2), segnali=signals, ampiezza=breadth)




# ------------------------------------------------------------- motore di confronto

def run(series, meta, rows, macro, bench_of, risk, cache_path, cache_key):
    """Forza relativa nella famiglia, collaudo storico, strategia migliore per il livello di rischio, regime."""
    import json
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        cache = {}
    if cache.get("chiave") == cache_key:
        table = cache["tabella"]
    else:
        calendar = series.get("ACWI", series.get("SPY"))["d"]
        table = calibrate({t: series[t] for t in rows}, meta, bench_of, calendar)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(dict(chiave=cache_key, tabella=table)), encoding="utf-8")
    reg = regime(series, macro, [t for t in rows if FAMILY.get(meta[t]["classe"]) == "azionario"])
    fams = {}
    for t, r in rows.items():
        fams.setdefault(FAMILY.get(meta[t]["classe"], "altro"), {})[t] = r["tm"]["composito"]
    strength = {}
    for vals in fams.values():
        strength.update(percentiles(vals) if len(vals) >= 8 else {t: 50.0 for t in vals})
    out = {}
    for t in rows:
        fam = FAMILY.get(meta[t]["classe"], "altro")
        out[t] = dict(famiglia=fam, forza=strength[t], strategia=choose_strategy(series[t]["c"], risk),
                      probabilita=lookup(table, fam, strength[t]))
    # posizione nel gruppo per forza relativa
    groups = {}
    for t in rows:
        groups.setdefault(meta[t]["gruppo"], []).append(t)
    for g, ts in groups.items():
        ts.sort(key=lambda t: -strength[t])
        for i, t in enumerate(ts):
            out[t]["rango_forza"] = f"{i + 1}/{len(ts)}"
    return dict(strumenti=out, tabella=table, regime=reg)
