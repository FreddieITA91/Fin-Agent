"""Motori di confronto e decisione: regime di mercato, adeguatezza al profilo, strategie, collaudo storico, giudizio.

Il giudizio è l'esito di regole fisse e dichiarate, non una consulenza: la pagina lo mostra con le
motivazioni, le probabilità misurate sul passato e il registro di verifica.
"""
from __future__ import annotations

import math
from bisect import bisect_left
from statistics import median

from fa_analysis import clamp, rsi, tech_metrics

FAMILY = {"ETF azionario": "azionario", "Azione": "azionario", "ETF obbligazionario": "obbligazionario",
          "Monetario": "monetario", "Materie prime": "altro", "Valute": "altro", "Cripto": "altro"}
MACRO = {"ETF azionario": "Azioni", "Azione": "Azioni", "ETF obbligazionario": "Obbligazioni",
         "Monetario": "Liquidità e monetario", "Materie prime": "Materie prime e oro",
         "Valute": "Alternativi", "Cripto": "Alternativi"}

BUCKETS = [(0, 20), (20, 40), (40, 60), (60, 80), (80, 101)]

POSITIVE = {"Compra", "Accumula"}
NEGATIVE = {"Evita", "Vendi", "Alleggerisci"}

DEFAULT_PROFILE = {
    "obiettivo": "bilanciato",          # crescita | reddito | bilanciato | preservazione
    "orizzonte_anni": 5,
    "rischio": "medio",                 # basso | medio | alto
    "max_peso_posizione": 0.10,
    "max_peso_fondo_diversificato": 0.50,  # ETF ampi (mondo, S&P 500, aggregati obbligazionari, monetari)
    "valuta": "EUR",
    "esclusioni": [],                   # ticker o classi da non proporre
    "allocazione_obiettivo": None,      # es. {"Azioni":60,"Obbligazioni":30,...}; se assente si deriva
}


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


def regime_adjustment(label, family):
    table = {"Propenso al rischio": {"azionario": 5, "obbligazionario": -2, "monetario": -4, "altro": 1},
             "Neutrale": {},
             "Avverso al rischio": {"azionario": -7, "obbligazionario": 3, "monetario": 5, "altro": 1}}
    return table.get(label, {}).get(family, 0)


# ------------------------------------------------------------- profilo

def target_allocation(profile):
    if profile.get("allocazione_obiettivo"):
        a = {k: float(v) for k, v in profile["allocazione_obiettivo"].items()}
    else:
        base = {"preservazione": (20, 60, 15, 5), "reddito": (40, 45, 10, 5),
                "bilanciato": (60, 30, 5, 5), "crescita": (80, 10, 5, 5)}[profile.get("obiettivo", "bilanciato")]
        a = dict(zip(["Azioni", "Obbligazioni", "Liquidità e monetario", "Materie prime e oro"], map(float, base)))
        shift = {"basso": -10, "medio": 0, "alto": 10}.get(profile.get("rischio"), 0)
        move = min(a["Obbligazioni"], shift) if shift > 0 else max(-a["Azioni"], shift)
        a["Azioni"] += move
        a["Obbligazioni"] -= move
        if profile.get("orizzonte_anni", 5) < 3:
            m = min(15, a["Azioni"])
            a["Azioni"] -= m
            a["Liquidità e monetario"] += m
    tot = sum(a.values()) or 1
    return {k: round(100 * v / tot, 1) for k, v in a.items()}


def profile_fit(profile, inst, tm, yld):
    """Adeguatezza 0-100 dello strumento a obiettivo, orizzonte e tolleranza al rischio, con motivazioni."""
    notes = []
    if inst["t"] in profile.get("esclusioni", []) or inst["classe"] in profile.get("esclusioni", []):
        return 0.0, ["escluso dal profilo"]
    limit = {"basso": 0.11, "medio": 0.24, "alto": 0.45}.get(profile.get("rischio"), 0.24)
    if inst["classe"] == "Azione":
        # un titolo singolo pesa poco nel portafoglio: la tolleranza vale per il totale, non per la singola riga
        limit *= 1.6
    v = tm["vol1a"]
    fit = 100.0 if v <= limit else max(0.0, 100 - (v - limit) / limit * 100)
    if v > limit:
        notes.append(f"volatilità {100 * v:.0f}% oltre il {100 * limit:.0f}% tollerato per questo tipo di strumento")
    fam = FAMILY.get(inst["classe"], "altro")
    h = profile.get("orizzonte_anni", 5)
    if h < 2 and fam in ("azionario", "altro"):
        fit -= 25
        notes.append("orizzonte breve per uno strumento rischioso")
    elif h >= 7 and fam == "azionario":
        fit += 8
        notes.append("orizzonte lungo adatto all'azionario")
    elif h >= 7 and fam == "monetario":
        fit -= 15
    obj = profile.get("obiettivo", "bilanciato")
    if obj == "reddito":
        if yld and yld >= 3:
            fit += 15
            notes.append(f"rendimento da cedole/dividendi {yld:.1f}%")
        elif fam == "azionario" and (not yld or yld < 1):
            fit -= 10
    elif obj == "crescita" and fam == "azionario":
        fit += 6
    elif obj == "preservazione":
        if fam in ("monetario", "obbligazionario") and v < 0.08:
            fit += 12
        if tm["dd_max_1a"] < -0.25:
            fit -= 15
            notes.append(f"ribasso massimo annuo {100 * tm['dd_max_1a']:.0f}%")
    if not inst.get("ue", True):
        notes.append("ETF USA non acquistabile da investitore retail UE (vedi equivalente UCITS)")
    return clamp(fit), notes


# ------------------------------------------------------------- giudizio

def decide(score, held, weight, max_w, fit, signal_out, eu=True, eu_alt=None):
    """Restituisce (giudizio, motivo). Le soglie sono fisse e dichiarate nella pagina."""
    if held:
        if fit < 25:
            return ("Vendi" if score < 45 else "Alleggerisci"), "strumento fuori dal profilo di rischio"
        d = "Accumula" if score >= 64 else "Mantieni" if score >= 50 else "Alleggerisci" if score >= 40 else "Vendi"
        why = f"punteggio {score:.0f}"
        if weight is not None and weight > max_w and d in ("Accumula", "Mantieni"):
            if weight > max_w * 1.3:
                d, why = "Alleggerisci", f"peso {weight * 100:.0f}% oltre il limite del {max_w * 100:.0f}% (punteggio {score:.0f})"
            else:
                d, why = "Mantieni", f"peso {weight * 100:.0f}% vicino al limite del {max_w * 100:.0f}%"
        return d, why
    if fit < 35:
        return "Non adatto", "non coerente con obiettivo, orizzonte o rischio del profilo"
    if score >= 66 and signal_out:
        return "Osserva", f"punteggio {score:.0f} ma la strategia scelta è fuori dal mercato"
    if score >= 66:
        if not eu:
            alt = f"; equivalente acquistabile: {eu_alt}" if eu_alt else ""
            return "Osserva", f"punteggio {score:.0f}, ETF USA non acquistabile da investitore retail UE{alt}"
        return "Compra", f"punteggio {score:.0f}"
    if score >= 54:
        return "Osserva", f"punteggio {score:.0f}: interessante ma sotto la soglia di acquisto (66)"
    return "Evita", f"punteggio {score:.0f} sotto 54"


def entry_plan(decision, tm, strat):
    if decision not in POSITIVE:
        return None
    if strat and not strat["investita_ora"]:
        return "attendere il segnale della strategia scelta"
    if (tm.get("rsi14") or 50) > 72 or tm["dal_massimo"] > -0.01:
        return "ingresso graduale in 3-4 tranche (prezzo vicino ai massimi)"
    if tm["vol1a"] > 0.35:
        return "ingresso graduale (volatilità elevata)"
    return "ingresso ora o in 2 tranche"


def levels(tm, analyst_target, cal):
    px = tm["prezzo"]
    sigma20 = tm["vol60"] * math.sqrt(20 / 252)
    stop = px * (1 - 2.2 * sigma20)
    if tm["sma200"] and tm["sma200"] < px and tm["sma200"] > stop:
        stop = tm["sma200"] * 0.99
    target = analyst_target
    if not target and cal and cal.get("p90_r60") is not None:
        target = px * (1 + max(cal["p90_r60"] * 0.8, sigma20))
    return dict(invalidazione=round(stop, 4), obiettivo=round(target, 4) if target else None,
                rischio_pct=round(stop / px - 1, 4), potenziale_pct=round(target / px - 1, 4) if target else None)
