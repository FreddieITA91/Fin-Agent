"""Stress test a ritroso e taratura robusta delle regole del consulente.

Ricostruisce mese per mese, usando solo i prezzi disponibili a quella data, il portafoglio che le regole del
consulente avrebbero costruito (base azionaria, satelliti scelti per forza relativa, obbligazioni, oro, monetario,
correzione tattica per regime) e ne misura rendimento, rischio e comportamento nelle crisi.

Taratura: griglia di parametri valutata
  1. su finestre mobili di 3 anni (conta la mediana e la peggiore, non il solo totale);
  2. con selezione «a plateau»: il punteggio di una combinazione è la media con le combinazioni vicine, per
     non premiare un picco isolato frutto del caso;
  3. in avanti (walk-forward): parametri scelti sul periodo iniziale e verificati su quello successivo.

Limiti dichiarati: universo di oggi (bias di sopravvivenza sulle azioni), giudizio approssimato dalla sola forza
tecnica (fondamentali e notizie storiche non sono disponibili), costi di transazione stimati, imposte escluse.

Uso:
  python fa_backtest.py --cache ../bt_cache.json.gz --out fa_tuning.json
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import time
from datetime import date
from pathlib import Path

import numpy as np

from fa_advisor import CRISES

ROOT = Path(__file__).resolve().parent
EXTRA = ["SPY", "ACWI", "EEM", "VGK", "TLT", "IEF", "GLD", "DBC", "EURUSD=X", "EURGBP=X", "EURCHF=X", "EURDKK=X", "EURSEK=X"]
FRED_IDS = ["VIXCLS", "BAMLH0A0HYM2"]


# ------------------------------------------------------------------ dati

def download(cache: Path):
    from fa_research import Client, chart, fred
    uni = json.loads((ROOT / "fa_universe.json").read_text(encoding="utf-8"))
    tickers = [s["t"] for s in uni["strumenti"] if s.get("ue", True)] + EXTRA
    client = Client(timeout=40)
    series, gaps = {}, {}
    for t in dict.fromkeys(tickers):
        try:
            series[t] = chart(client, t, "dal:2008-01-01")
        except Exception as exc:
            gaps[t] = str(exc)[:120]
    fr = Client(timeout=40, ua="FinAgent-research/4.0")
    macro = {}
    for sid in FRED_IDS:
        try:
            macro[sid] = fred(fr, sid, days=9000)
        except Exception as exc:
            gaps[sid] = str(exc)[:120]
    with gzip.open(cache, "wt", encoding="utf-8") as fh:
        json.dump(dict(serie=series, macro=macro, gap=gaps, scaricato=date.today().isoformat()), fh)
    return len(series), gaps



def load(cache: Path):
    with gzip.open(cache, "rt", encoding="utf-8") as fh:
        return json.load(fh)


# ------------------------------------------------------------------ preparazione

class Market:
    """Prezzi allineati al calendario di Borsa Italiana (SWDA.MI), in valuta locale e in euro."""

    def __init__(self, data, start="2011-01-03"):
        from fa_portfolio import FX
        uni = json.loads((ROOT / "fa_universe.json").read_text(encoding="utf-8"))
        self.meta = {m["t"]: m for m in uni["strumenti"]}
        ser = data["serie"]
        cal = ser["SWDA.MI"]["d"]
        self.days = cal
        self.idx = {d: i for i, d in enumerate(cal)}
        self.start = next(i for i, d in enumerate(cal) if d >= start)
        n = len(cal)
        self.tickers = [t for t in ser if t in self.meta and self.meta[t].get("ue", True)] + [t for t in ("SPY", "ACWI") if t in ser]
        self.tickers = list(dict.fromkeys(self.tickers))
        k = len(self.tickers)
        self.loc = np.full((n, k), np.nan)
        self.eur = np.full((n, k), np.nan)

        def ffill(s):
            out = np.full(n, np.nan)
            j, last = 0, np.nan
            dd, cc = s["d"], s["c"]
            for i, day in enumerate(cal):
                while j < len(dd) and dd[j] <= day:
                    last = cc[j]
                    j += 1
                out[i] = last
            return out
        fx = {}
        for ccy, t in FX.items():
            if t in ser:
                fx[ccy] = ffill(dict(d=ser[t]["d"], c=ser[t]["p"])) * (100 if ccy == "GBp" else 1)
        for j, t in enumerate(self.tickers):
            col = ffill(ser[t])
            self.loc[:, j] = col
            ccy = ser[t].get("valuta") or "EUR"
            self.eur[:, j] = col if ccy == "EUR" else col / fx.get(ccy, np.full(n, np.nan))
        self.col = {t: j for j, t in enumerate(self.tickers)}
        # primo giorno con dati
        self.first = {t: int(np.argmax(~np.isnan(self.loc[:, j]))) if not np.isnan(self.loc[:, j]).all() else n
                      for t, j in self.col.items()}
        self.macro = {}
        for sid, pts in (data.get("macro") or {}).items():
            self.macro[sid] = ffill(dict(d=[p[0] for p in pts], c=[p[1] for p in pts]))

    def fam(self, t):
        cl = self.meta.get(t, {}).get("classe", "")
        return {"Azione": "az", "ETF azionario": "az", "ETF obbligazionario": "ob", "Monetario": "mm"}.get(cl, "altro")


def features(mk: Market, i):
    """Forza (composito tecnico come nel motore di analisi) e trend alla seduta i, solo con dati fino a i."""
    out = {}
    for t, j in mk.col.items():
        if mk.first[t] > i - 272:
            continue
        c = mk.loc[i - 272:i + 1, j]
        if np.isnan(c).any():
            continue
        lr = np.diff(np.log(c[-253:]))
        vol = max(float(lr.std() * math.sqrt(252)), 0.04)
        sma200 = float(c[-200:].mean())
        m12_1 = c[-22] / c[-253] - 1
        dev = c[-1] / sma200 - 1
        e = mk.eur[i - 272:i + 1, j]
        r12e = float(e[-22] / e[-253] - 1) if not np.isnan(e[[-22, -253]]).any() else None
        out[t] = dict(comp=0.6 * m12_1 / vol + 0.4 * dev / vol, sopra=c[-1] > sma200, vol=vol, r12e=r12e)
    base = out.get("SWDA.MI", {}).get("r12e")
    for t, o in out.items():  # rendimento 12-1 mesi in euro meno quello della base azionaria mondiale
        o["rel"] = o["r12e"] - base if o["r12e"] is not None and base is not None else None
    for fam in ("az", "ob", "altro", "mm"):
        ts = [t for t in out if mk.fam(t) == fam]
        vals = sorted(out[t]["comp"] for t in ts)
        nn = len(vals)
        for t in ts:
            v = out[t]["comp"]
            lo = np.searchsorted(vals, v, "left")
            hi = np.searchsorted(vals, v, "right")
            out[t]["pct"] = 100 * (lo + (hi - lo) / 2) / nn if nn >= 8 else 50.0
    return out


def regime_at(mk: Market, i, feats):
    score = 0.0
    for t in ("SPY", "ACWI"):
        f = feats.get(t)
        if f:
            score += 1 if f["sopra"] else -1
    vix = mk.macro.get("VIXCLS")
    if vix is not None and not np.isnan(vix[i]):
        v = vix[i]
        score += 1 if v < 17 else 0 if v < 24 else -1 if v < 32 else -2
    hy = mk.macro.get("BAMLH0A0HYM2")
    if hy is not None and i > 260 and not np.isnan(hy[i]):
        diff = hy[i] - np.nanmedian(hy[i - 252:i + 1])
        score += 1 if diff < -0.25 else -1 if diff > 0.6 else 0
    eq = [f for t, f in feats.items() if mk.fam(t) == "az"]
    if eq:
        b = sum(f["sopra"] for f in eq) / len(eq)
        score += 1 if b > 0.6 else -1 if b < 0.4 else 0
    return "propenso" if score >= 2 else "avverso" if score <= -1 else "neutrale"


class Prepared:
    """Tutto ciò che non dipende dai parametri, calcolato una volta per seduta di ribilanciamento mensile."""

    def __init__(self, mk: Market, step=21, only_etf=False):
        self.mk, self.only_etf = mk, only_etf
        self.dates = list(range(mk.start, len(mk.days) - 1, step))
        self.feats, self.reg, self.eqrank, self.corr = {}, {}, {}, {}
        core = {"SWDA.MI", "VWCE.DE", "ISAC.MI", "SPY", "ACWI"}
        self.core = core
        for i in self.dates:
            f = features(mk, i)
            self.feats[i] = f
            self.reg[i] = regime_at(mk, i, f)
            self._rank(i, f, core)

    def _rank(self, i, f, core):
        mk, only_etf = self.mk, self.only_etf
        cand = sorted([t for t in f if mk.fam(t) == "az" and t not in core and mk.meta.get(t, {}).get("ue", True)
                       and not (mk.meta[t].get("diversificato") and mk.meta[t].get("area") == "Mondo")
                       and not (only_etf and mk.meta[t]["classe"] == "Azione")],
                      key=lambda t: -f[t]["pct"])[:40]
        self.eqrank[i] = cand
        cols = [mk.col[t] for t in cand + ["SWDA.MI"]]
        r = np.diff(np.log(mk.eur[i - 252:i + 1, cols]), axis=0)
        with np.errstate(invalid="ignore", divide="ignore"):
            cm = np.corrcoef(r.T)
        self.corr[i] = ({t: k for k, t in enumerate(cand + ["SWDA.MI"])}, np.nan_to_num(cm))


# ------------------------------------------------------------------ regole del consulente

def target(risk, objective="bilanciato", propria=None):
    """`propria`: allocazione_obiettivo scritta nel profilo; vale al posto di quella derivata dall'obiettivo."""
    from fa_advisor import target_allocation
    a = target_allocation(dict(obiettivo=objective, rischio=risk, orizzonte_anni=5, allocazione_obiettivo=propria))
    return dict(az=a.get("Azioni", 0) / 100, ob=a.get("Obbligazioni", 0) / 100,
                mm=a.get("Liquidità e monetario", 0) / 100, oro=a.get("Materie prime e oro", 0) / 100)


BONDS_FIXED = ["SEGA.MI", "IEAC.MI"]
GOLD = ["SGLD.MI", "CMOD.MI", "PHAU.MI"]


def protected(pp: Prepared, i, P):
    f = pp.feats[i].get("SWDA.MI")
    return bool(P.get("protezione")) and f is not None and not f["sopra"]


def weights_at(pp: Prepared, i, P, tgt, held_sats):
    mk, f = pp.mk, pp.feats[i]
    alloc = dict(tgt)
    reg = pp.reg[i]
    if P["tattica"]:
        d = P["tattica"] / 100
        if reg == "avverso":
            d = min(d, alloc["az"])
            alloc["az"] -= d
            alloc["mm"] += d
        elif reg == "propenso":
            src = "mm" if alloc["mm"] >= d else "ob"
            d = min(d, alloc[src])
            alloc[src] -= d
            alloc["az"] += d
    if P.get("valutazione") and getattr(pp, "ecy", None):  # quota azionaria spostata dai rendimenti attesi (CAPE, Campbell-Shiller)
        z = pp.ecy.get(mk.days[i][:7])
        if z is not None:
            d = max(-1.0, min(1.0, z)) * P["valutazione"] / 100
            d = max(-alloc["az"], min(d, alloc["ob"]))
            alloc["az"] += d
            alloc["ob"] -= d
    if P.get("difesa"):  # parte del vantaggio atteso spesa per meno rischio: punti di azioni spostati sulla liquidità
        d = min(P["difesa"], alloc["az"])
        alloc["az"] -= d
        alloc["mm"] += d
    prot = protected(pp, i, P)
    if prot:  # protezione della base: azionario mondiale sotto la media a 200 sedute -> parte delle azioni in liquidità
        d = alloc["az"] * P["protezione"]
        alloc["az"] -= d
        alloc["mm"] += d
    w = {}
    # liquidità
    if "XEON.MI" in f or mk.first.get("XEON.MI", 10 ** 9) <= i:
        w["XEON.MI"] = alloc["mm"]
    # oro e materie prime: il più forte disponibile
    golds = [t for t in GOLD if t in f]
    if golds and alloc["oro"] > 0:
        w[max(golds, key=lambda t: f[t]["pct"])] = alloc["oro"]
    else:
        w["XEON.MI"] = w.get("XEON.MI", 0) + alloc["oro"]
    # obbligazioni
    k, mode = P["obbligazioni"]
    if mode == "fisso":
        bs = [t for t in BONDS_FIXED[:k] if t in f] or [t for t in BONDS_FIXED if t in f][:1]
    else:
        cand = sorted([t for t in f if mk.fam(t) == "ob"], key=lambda t: -f[t]["pct"])
        bs = cand[:1]
        if k == 2 and cand:
            g0 = mk.meta[cand[0]]["gruppo"]
            nxt = next((t for t in cand[1:] if mk.meta[t]["gruppo"] != g0), None)
            if nxt:
                bs.append(nxt)
    for t in bs:
        w[t] = w.get(t, 0) + alloc["ob"] / len(bs)
    # satelliti
    sleeve = alloc["az"] * P["satelliti"]
    sats = []
    if sleeve > 0:
        idx, cm = pp.corr[i]
        ok = lambda t: (not P["trend"] or f[t]["sopra"]) and (not P.get("relativo") or (f[t].get("rel") or -1) > 0)
        sectors = {}
        per_sec = int(P.get("per_settore") or 2)

        def sector(t):
            return mk.meta[t].get("settore") or t

        def can_add(t):
            if sectors.get(sector(t), 0) >= per_sec:
                return False
            if t in idx and cm[idx[t], idx["SWDA.MI"]] > 0.92:
                return False
            return all(not (t in idx and s in idx and cm[idx[t], idx[s]] > 0.8) for s in sats)
        exit_at = P["ingresso"] if P["uscita"] is None else P["uscita"]
        for t in held_sats:  # isteresi: chi è già dentro resta finché non scende sotto la soglia d'uscita
            if t in f and f[t]["pct"] >= exit_at and ok(t) and can_add(t) and len(sats) < P["n"]:
                sats.append(t)
                sectors[sector(t)] = sectors.get(sector(t), 0) + 1
        for t in pp.eqrank[i]:
            if len(sats) >= P["n"]:
                break
            if t in sats or f[t]["pct"] < P["ingresso"] or not ok(t) or not can_add(t):
                continue
            sats.append(t)
            sectors[sector(t)] = sectors.get(sector(t), 0) + 1
    used = 0.0
    fq = P.get("fattori_quota", 0)
    if fq:  # quota fattoriale stabile (value, momentum, quality...): pesi uguali o i più forti tra i fattori disponibili
        fs = [t for t in P.get("fattori", ()) if t in f]
        if P.get("fattori_modo") == "forza" and len(fs) > 2:
            fs = sorted(fs, key=lambda t: -f[t]["pct"])[:2]
        for t in fs:
            w[t] = w.get(t, 0) + alloc["az"] * fq / len(fs)
            used += alloc["az"] * fq / len(fs)
    sw = {}
    for t in sats:
        cap = 0.10 if mk.meta[t]["classe"] == "Azione" else 0.15
        sw[t] = min(cap, sleeve / len(sats))
    max_sec = float(P.get("max_settore") or 0.10)
    for sec in {sector(t) for t in sats}:  # tetto di settore, come nel consulente: l'eccesso torna alla base
        ts = [t for t in sats if sector(t) == sec]
        tw = sum(sw[t] for t in ts)
        if tw > max_sec:
            for t in ts:
                sw[t] *= max_sec / tw
    for t in sats:
        w[t] = sw[t]
        used += sw[t]
    w["SWDA.MI"] = alloc["az"] - used
    tot = sum(w.values())
    return {t: v / tot for t, v in w.items() if v > 1e-6}, sats, reg


TAX = 0.26        # plusvalenze (redditi diversi e di capitale)
TAX_GOV = 0.125   # ETF di titoli di Stato (approssimazione: tutta la quota governativa)


def tax_rate(mk, t):
    m = mk.meta.get(t, {})
    return TAX_GOV if m.get("gruppo") == "Obbligazioni governative" else TAX


def simulate(pp: Prepared, P, tgt, start=None, end=None, cost=0.001, log=False, taxes=True, ritardo=0, ordine=0.0):
    """Valore giornaliero del portafoglio in euro, ribilanciato ogni P['ribilancia'] sedute.
    Con taxes=True ogni vendita in guadagno paga l'imposta italiana alla data (costo medio di carico);
    le minusvalenze sulle azioni compensano le plusvalenze azionarie della stessa operazione, quelle sugli
    ETF no (redditi di capitale contro redditi diversi). Le plusvalenze non realizzate restano differite.
    Con ritardo=k il segnale è calcolato con i dati della data di ribilancio ma l'ordine è eseguito k sedute dopo:
    nel frattempo il portafoglio resta con i vecchi pesi (nessun dato futuro entra nella decisione).
    ordine = commissione fissa per ordine come quota del capitale (1 € su 10.000 € = 0,0001)."""
    mk = pp.mk
    step = P["ribilancia"] // 21
    monthly = [d for d in pp.dates if (start is None or d >= start) and (end is None or d < end)]
    if len(monthly) < 4 * step:
        return None
    # ribilancio programmato, più un controllo mensile: se lo stato della protezione cambia si interviene subito
    dates, state = [], None
    for k, d in enumerate(monthly):
        st = protected(pp, d, P)
        if k % step == 0 or st != state:
            dates.append(d)
        state = st
    haircut = getattr(pp, "haircut", 0.0)
    last = end if end is not None else len(mk.days) - 1
    vals = [1.0]
    days = [dates[0]]
    held, cur_w, value, turnover, history = [], {}, 1.0, 0.0, []
    basis, tax_paid = {}, 0.0  # costo di carico in euro (stessa scala di value)
    for a, b in zip(dates, dates[1:] + [last]):
        w, held, reg = weights_at(pp, a, P, tgt, held)
        if ritardo and cur_w and a + ritardo < b:
            ts0 = list(cur_w)
            px0 = mk.eur[a:a + ritardo + 1, [mk.col[t] for t in ts0]]
            rel0 = px0 / px0[0]
            rel0 = np.where(np.isnan(rel0), 1.0, rel0)
            if haircut:
                decay0 = (1 - haircut) ** (np.arange(len(rel0)) / 252)
                for k, t in enumerate(ts0):
                    if mk.meta.get(t, {}).get("classe") == "Azione":
                        rel0[:, k] *= decay0
            wv0 = np.array([cur_w[t] for t in ts0])
            path0 = rel0 @ wv0
            vals.extend((value * path0[1:]).tolist())
            days.extend(range(a + 1, a + ritardo + 1))
            end0 = rel0[-1] * wv0
            cur_w = {t: float(x) for t, x in zip(ts0, end0 / end0.sum())}
            value *= float(path0[-1])
            a += ritardo
        band = P.get("banda", 0)
        if band and cur_w:  # banda di tolleranza: chi è vicino al suo peso non si tocca (meno costi e tasse)
            keep = {t: cur_w[t] for t in w if t in cur_w and abs(cur_w[t] - w[t]) <= band * w[t]}
            rest = {t: v for t, v in w.items() if t not in keep}
            free, tot = 1 - sum(keep.values()), sum(rest.values())
            if keep and rest and tot > 0 and free > 0:
                w = dict(keep, **{t: v * free / tot for t, v in rest.items()})
        strat = P.get("strategico", 0)
        if strat and cur_w:  # ribilanciamento strategico (Harvey et al.): con la base sotto la media a 200 sedute non si ricompra azionario
            f = pp.feats[a].get("SWDA.MI")
            if f is not None and not f["sopra"]:
                isq = lambda t: mk.meta.get(t, {}).get("classe") in ("Azione", "ETF azionario")
                ce, ne = sum(v for t, v in cur_w.items() if isq(t)), sum(v for t, v in w.items() if isq(t))
                if ne > ce and ne < 1:
                    te = ce + (ne - ce) * (1 - strat)
                    w = {t: v * (te / ne if isq(t) else (1 - te) / (1 - ne)) for t, v in w.items()}
        trade = sum(abs(w.get(t, 0) - cur_w.get(t, 0)) for t in set(w) | set(cur_w))
        turnover += trade / 2
        if taxes:
            stock_net, tax = 0.0, 0.0
            for t in set(w) | set(cur_w):
                pos, new = value * cur_w.get(t, 0), value * w.get(t, 0)
                if new < pos - 1e-12 and pos > 0:
                    gain = (pos - new) * (1 - basis.get(t, pos) / pos)
                    basis[t] = basis.get(t, pos) * new / pos
                    if mk.meta.get(t, {}).get("classe") == "Azione":
                        stock_net += gain
                    elif gain > 0:
                        tax += gain * tax_rate(mk, t)
                elif new > pos:
                    basis[t] = basis.get(t, 0.0) + (new - pos)
            tax += max(0.0, stock_net) * TAX
            if tax:
                tax_paid += tax / value
                for t in basis:
                    basis[t] *= 1 - tax / value
                value -= tax
        value *= 1 - cost * trade
        if ordine:
            value *= 1 - ordine * sum(abs(w.get(t, 0) - cur_w.get(t, 0)) > 0.002 for t in set(w) | set(cur_w))
        ts = list(w)
        cols = [mk.col[t] for t in ts]
        px = mk.eur[a:b + 1, cols]
        rel = px / px[0]
        rel = np.where(np.isnan(rel), 1.0, rel)
        if haircut:  # le azioni di oggi sono le sopravvissute: si toglie una stima del vantaggio non replicabile
            decay = (1 - haircut) ** (np.arange(len(rel)) / 252)
            for k, t in enumerate(ts):
                if mk.meta.get(t, {}).get("classe") == "Azione":
                    rel[:, k] *= decay
        wv = np.array([w[t] for t in ts])
        path = rel @ wv
        vals.extend((value * path[1:]).tolist())
        days.extend(range(a + 1, b + 1))
        end_w = rel[-1] * wv
        cur_w = {t: float(x) for t, x in zip(ts, end_w / end_w.sum())}
        value *= float(path[-1])
        if log:
            history.append(dict(data=mk.days[a], regime=reg, satelliti=list(held), pesi={t: round(v, 4) for t, v in w.items()}))
    years = (len(vals) - 1) / 252
    latenti = sum(max(0.0, value * x - basis.get(t, value * x)) * tax_rate(mk, t) for t, x in cur_w.items()) / value if taxes else 0.0
    return dict(latenti=latenti, v=np.array(vals), i=np.array(days), turnover=turnover / years if years else 0, storia=history,
                tasse=tax_paid / years if years else 0)


def versus(sim, ref):
    """Confronto con il passivo sulle stesse sedute: quota di finestre di 3 anni (passo trimestrale) vinte."""
    a, b = sim["v"], ref["v"]
    n = min(len(a), len(b))
    if n < 800 or sim["i"][0] != ref["i"][0]:
        return None
    wins = [a[s + 756] / a[s] > b[s + 756] / b[s] for s in range(0, n - 756, 63)]
    return float(np.mean(wins)) if wins else None


def metrics(sim, mk: Market, ref=None):
    v = sim["v"]
    r = v[1:] / v[:-1] - 1
    years = len(r) / 252
    peak = np.maximum.accumulate(v)
    dd = v / peak - 1
    cagr = v[-1] ** (1 / years) - 1
    vol = float(r.std() * math.sqrt(252))
    # finestre mobili di 3 anni, passo trimestrale
    w3 = []
    for s in range(0, len(v) - 756, 63):
        seg = v[s:s + 757]
        pk = np.maximum.accumulate(seg)
        w3.append(((seg[-1] / seg[0]) ** (1 / 3) - 1, float((seg / pk - 1).min())))
    worst12 = min((v[s + 252] / v[s] - 1 for s in range(0, len(v) - 252, 21)), default=None)
    return dict(cagr=float(cagr), vol=vol, dd=float(dd.min()), calmar=float(cagr / abs(dd.min())) if dd.min() < 0 else None,
                sharpe=float(r.mean() / r.std() * math.sqrt(252)) if r.std() > 0 else None,
                w3_med=float(np.median([x[0] for x in w3])) if w3 else None, w3_p10=float(np.percentile([x[0] for x in w3], 10)) if w3 else None,
                w3_dd_med=float(np.median([x[1] for x in w3])) if w3 else None, peggior_anno=float(worst12) if worst12 is not None else None,
                rotazione=float(sim["turnover"]), tasse_annue=float(sim.get("tasse", 0)), dal=mk.days[int(sim["i"][0])], al=mk.days[int(sim["i"][-1])],
                batte_passivo_3a=versus(sim, ref) if ref is not None else None)


def crisis_returns(sim, mk: Market):
    pos = {int(d): k for k, d in enumerate(sim["i"])}
    out = {}
    for name, a, b in CRISES:
        ia = next((k for k, d in enumerate(mk.days) if d >= a), None)
        ib = next((k for k, d in enumerate(mk.days) if d >= b), None)
        if ia in pos and ib in pos:
            seg = sim["v"][pos[ia]:pos[ib] + 1]
            out[name] = dict(rendimento=float(seg[-1] / seg[0] - 1), ribasso=float((seg / np.maximum.accumulate(seg) - 1).min()))
    return out


# ------------------------------------------------------------------ taratura

LIMITS = {"basso": dict(dd=0.18, vol=0.08), "medio": dict(dd=0.25, vol=0.11), "alto": dict(dd=0.33, vol=0.15)}
GRID = dict(satelliti=[0.0, 0.1, 0.2, 0.3, 0.4], n=[3, 5, 8], ingresso=[60, 75, 90], uscita=[None, 60], banda=[0, 0.5], trend=[False, True],
            ribilancia=[63], tattica=[0, 5, 10], obbligazioni=[(2, "forza"), (2, "fisso")], relativo=[False, True], difesa=[0, 0.05, 0.10],
            protezione=[0])  # protezione con media a 200 sedute: provata, costa 1,5-3,5 punti l'anno per pochi punti di ribasso
BASELINE = dict(satelliti=0.2, n=5, ingresso=75, uscita=None, trend=False, ribilancia=21, tattica=5, obbligazioni=(2, "forza"), banda=0, relativo=False, protezione=0, difesa=0)
PASSIVE = dict(satelliti=0.0, n=3, ingresso=90, uscita=None, trend=False, ribilancia=63, tattica=0, obbligazioni=(2, "fisso"), banda=0, relativo=False, protezione=0, difesa=0)
OBJECTIVE = "bilanciato"  # obiettivo del profilo (bilanciato, crescita, ...): stessa allocazione strategica del consulente
ALLOCAZIONE = {}  # {livello di rischio del profilo: allocazione_obiettivo}, se il profilo ne ha una propria
HAIRCUT = 0.03  # vantaggio annuo stimato delle azioni sopravvissute, tolto nelle simulazioni con azioni singole


def canon(P):
    P = dict(P)
    if P["satelliti"] == 0:
        P.update(n=3, ingresso=90, uscita=None, trend=False, relativo=False)
    if P["uscita"] is not None and P["uscita"] >= P["ingresso"]:
        P["uscita"] = None  # una soglia d'uscita non inferiore a quella d'ingresso equivale a nessuna isteresi
    return P


def key(P):
    return json.dumps(canon(P), sort_keys=True)


def objective(m, risk, ref=None):
    """Più rendimento, ma misurato in modo robusto: mediana e 10° percentile dei rendimenti su 3 anni,
    con penalità se ribasso massimo o volatilità superano quanto tollerato dal profilo e per la rotazione.
    Con il passivo di riferimento (ref) il traguardo è batterlo: penalità se il ribasso massimo è peggiore
    del suo e se il motore vince meno del 60% delle finestre di 3 anni."""
    lim = dict(LIMITS[risk])
    if ref is not None:  # il rischio dell'allocazione scelta (il passivo) è già accettato: si penalizza solo ciò che va oltre
        lim = dict(dd=max(lim["dd"], abs(ref["dd"])), vol=max(lim["vol"], ref["vol"]))
    s = 0.5 * m["w3_med"] + 0.5 * m["w3_p10"]
    s -= 2.0 * max(0.0, abs(m["dd"]) - lim["dd"])
    s -= 1.0 * max(0.0, m["vol"] - lim["vol"])
    s -= 0.002 * m["rotazione"]
    if ref is not None:
        s -= 2.0 * max(0.0, abs(m["dd"]) - abs(ref["dd"]) - 0.005)
        if m.get("batte_passivo_3a") is not None:
            s -= 0.05 * max(0.0, 0.6 - m["batte_passivo_3a"])
    return s


def beats(m, ref):
    """Il motore attivo è da preferire al passivo? Più rendimento senza più ribasso, oppure
    lo stesso rendimento con un ribasso chiaramente minore; e vince la maggioranza delle finestre di 3 anni."""
    more = m["cagr"] >= ref["cagr"] + 0.005 and abs(m["dd"]) <= abs(ref["dd"]) + 0.005
    safer = m["cagr"] >= ref["cagr"] - 0.002 and abs(m["dd"]) <= abs(ref["dd"]) - 0.03
    return (more or safer) and (m.get("batte_passivo_3a") or 0) >= 0.5


def neighbours(P):
    for k, vals in GRID.items():
        i = vals.index(P[k])
        for j in (i - 1, i + 1):
            if 0 <= j < len(vals):
                yield canon(dict(P, **{k: vals[j]}))


def tune(pp: Prepared, risk, start=None, end=None, pp_etf: Prepared | None = None):
    """Valuta ogni combinazione sull'universo completo e, se fornito, su quello con soli ETF come satelliti:
    il punteggio è la media dei due, così non vincono regole che funzionano solo grazie alle azioni
    sopravvissute fino a oggi."""
    import itertools
    tgt = target(risk, OBJECTIVE, ALLOCAZIONE.get(risk))
    combos = {}
    for vals in itertools.product(*GRID.values()):
        P = canon(dict(zip(GRID, vals)))
        combos.setdefault(key(P), P)
    res, res_etf = {}, {}
    ref = simulate(pp, PASSIVE, tgt, start, end)
    ref_m = metrics(ref, pp.mk)
    for k, P in combos.items():
        res[k] = (P, metrics(simulate(pp, P, tgt, start, end), pp.mk, ref))
        if pp_etf is not None:
            res_etf[k] = (P, metrics(simulate(pp_etf, P, tgt, start, end), pp.mk, ref))
    raw = {k: objective(m, risk, ref_m) for k, (P, m) in res.items()}
    if res_etf:
        raw = {k: 0.5 * raw[k] + 0.5 * objective(res_etf[k][1], risk, ref_m) for k in raw}
    plateau = {}
    for k, (P, m) in res.items():
        nb = [raw[key(q)] for q in neighbours(P) if key(q) in raw]
        plateau[k] = 0.5 * raw[k] + 0.5 * (sum(nb) / len(nb) if nb else raw[k])
    top = max(plateau.values())
    # spareggio: tra le combinazioni praticamente equivalenti (entro 0,2 punti) vince il ribasso massimo minore
    near = [k for k, v in plateau.items() if v >= top - 0.002]
    best = max(near, key=lambda k: (round(res[k][1]["dd"], 3), plateau[k]))
    if not beats(res[best][1], ref_m):  # nessuna regola attiva batte il passivo in modo convincente: si resta passivi
        best = key(canon(PASSIVE))
        if best not in res:
            res[best] = (canon(PASSIVE), metrics(ref, pp.mk, ref))
    return res[best][0], res, raw, plateau, res_etf


def _porta(mk, pp, pp_etf, P, tgt, m_test):
    """Porta statistica del consiglio 2026-12-14 (claude-1-1) sui parametri scelti: solo informativa, non cambia la scelta."""
    if canon(P) == canon(PASSIVE):
        return None
    from fa_verifica import quattro_prove
    r = quattro_prove(mk, pp, pp_etf, P, tgt, m_test)
    return dict(passa=r["passa_porta"], prove_multiple=m_test,
                prove={k: dict(diff=v["porta"]["diff_annuo"], estremo_inf=v["porta"]["estremo_inf"]) for k, v in r["prove"].items()})


def run(cache: Path, out: Path, split="2019-01-02"):
    t0 = time.time()
    data = load(cache)
    mk = Market(data)
    pp = Prepared(mk)
    pp.haircut = HAIRCUT
    pp_etf = Prepared.__new__(Prepared)  # stesse caratteristiche, satelliti solo tra gli ETF
    pp_etf.__dict__.update(pp.__dict__)
    pp_etf.only_etf, pp_etf.eqrank, pp_etf.corr, pp_etf.haircut = True, {}, {}, 0.0
    for i in pp.dates:
        pp_etf._rank(i, pp.feats[i], pp.core)
    isplit = next(i for i, d in enumerate(mk.days) if d >= split)
    report = dict(generato=date.today().isoformat(), obiettivo=OBJECTIVE, dati_dal=mk.days[mk.start], dati_al=mk.days[-1], profili={},
                  griglia={k: [list(v) if isinstance(v, tuple) else v for v in vals] for k, vals in GRID.items()},
                  crisi=[dict(nome=n, dal=a, al=b) for n, a, b in CRISES], strumenti=len(mk.tickers))
    for risk in ("basso", "medio", "alto"):
        tgt = target(risk, OBJECTIVE, ALLOCAZIONE.get(risk))
        # 1. taratura sul periodo iniziale e verifica in avanti
        p_is, _, _, _, _ = tune(pp, risk, end=isplit, pp_etf=pp_etf)
        ref_oos = simulate(pp, PASSIVE, tgt, start=isplit)
        oos = {name: metrics(simulate(pp, P, tgt, start=isplit), mk, ref_oos)
               for name, P in (("tarati", p_is), ("attuali", BASELINE), ("passivo", PASSIVE))}
        oos_curve = {}
        for name, P in (("tarati", p_is), ("passivo", PASSIVE)):
            sim = simulate(pp, P, tgt, start=isplit)
            st = max(1, len(sim["v"]) // 300)
            oos_curve[name] = [[mk.days[int(d)], round(float(x), 4)] for d, x in zip(sim["i"][::st], sim["v"][::st])]
        # 2. taratura su tutto il periodo (parametri da usare oggi)
        best, res, raw, plateau, res_etf = tune(pp, risk, pp_etf=pp_etf)
        ranked = sorted(plateau, key=plateau.get, reverse=True)
        full = {}
        ref_full = simulate(pp, PASSIVE, tgt)
        for name, P in (("tarati", best), ("attuali", BASELINE), ("passivo", PASSIVE)):
            sim = simulate(pp, P, tgt, log=(name == "tarati"))
            m = metrics(sim, mk, ref_full)
            step = max(1, len(sim["v"]) // 400)
            full[name] = dict(parametri=canon(P), metriche=m, crisi=crisis_returns(sim, mk),
                              curva=[[mk.days[int(d)], round(float(x), 4)] for d, x in zip(sim["i"][::step], sim["v"][::step])])
            if name == "tarati":
                full[name]["ultimi_ribilanciamenti"] = sim["storia"][-6:]
        # sensibilità: effetto di ciascun parametro tenendo fermi gli altri ai valori scelti
        sens = {}
        for k, vals in GRID.items():
            row = []
            for v in vals:
                P = canon(dict(best, **{k: v}))
                kk = key(P)
                if kk in res:
                    m = res[kk][1]
                    me = res_etf[kk][1] if kk in res_etf else None
                    row.append(dict(valore=list(v) if isinstance(v, tuple) else v, cagr=m["cagr"], dd=m["dd"], w3_p10=m["w3_p10"], punteggio=raw.get(kk),
                                    batte=m.get("batte_passivo_3a"),
                                    cagr_etf=me["cagr"] if me else None, dd_etf=me["dd"] if me else None))
            sens[k] = row
        report["profili"][risk] = dict(
            allocazione=tgt, scelti=canon(best), limiti=LIMITS[risk],
            solo_etf={name: metrics(simulate(pp_etf, P, tgt), mk, ref_full) for name, P in (("tarati", best), ("attuali", BASELINE))},
            attivo_preferito=canon(best) != canon(PASSIVE), correzione_sopravvivenza=HAIRCUT,
            verifica_in_avanti=dict(taratura_fino_al=split, parametri_tarati_prima=canon(p_is), fuori_campione=oos, curve=oos_curve),
            periodo_intero=full, sensibilita=sens, combinazioni=len(res),
            porta_statistica=_porta(mk, pp, pp_etf, best, tgt, len(res)),
            prime=[dict(parametri=res[k][0], punteggio=round(plateau[k], 4), cagr=res[k][1]["cagr"], dd=res[k][1]["dd"], batte=res[k][1]["batte_passivo_3a"]) for k in ranked[:10]])
        print(risk, canon(best), {k: round(v, 3) for k, v in full["tarati"]["metriche"].items() if isinstance(v, float)}, f"{time.time() - t0:.0f}s", flush=True)
    report["durata_s"] = round(time.time() - t0, 1)
    out.write_text(json.dumps(report, ensure_ascii=False, default=lambda o: list(o) if isinstance(o, tuple) else str(o)), encoding="utf-8")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=ROOT / "fa_tuning.json")
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--profile", type=Path, help="profilo.json dello stato: la taratura usa il suo obiettivo")
    args = ap.parse_args()
    global OBJECTIVE
    if args.profile and args.profile.exists():
        prof = json.loads(args.profile.read_text(encoding="utf-8"))
        OBJECTIVE = prof.get("obiettivo") or OBJECTIVE
        if prof.get("allocazione_obiettivo"):
            ALLOCAZIONE[prof.get("rischio", "medio")] = prof["allocazione_obiettivo"]
    if args.download or not args.cache.exists():
        print(download(args.cache))
    run(args.cache, args.out)


if __name__ == "__main__":
    main()
