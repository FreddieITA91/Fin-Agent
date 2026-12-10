"""Ciclo completo FinAgent: ricerca -> analisi -> approfondimento -> confronto -> decisione -> registro -> pagina.

Uso:
  python fa_run.py --state ../fin-agent-state --site site            # ciclo completo con rete
  python fa_run.py --state ... --site site --snapshot snap.json      # riusa un'istantanea (sviluppo)
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

import fa_analysis as A
import fa_decision as D
import fa_ledger as L
import fa_portfolio as P
import fa_scanner
from fa_research import FRED, Client, collect

ROOT = Path(__file__).resolve().parent
VERSION = "4.1.0"


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def pct(x, d=1):
    return f"{x * 100:+.{d}f}%" if x is not None else "n.d."


def run(state: Path, site: Path, snapshot: Path | None = None, save_snapshot: Path | None = None, now=None):
    t0 = time.time()
    now = now or datetime.now(timezone.utc)
    uni = load_json(ROOT / "fa_universe.json", {})
    profile = dict(D.DEFAULT_PROFILE, **load_json(state / "config" / "profilo.json", {}))
    portfolio = load_json(state / "config" / "portafoglio.json", {"posizioni": [], "liquidita_eur": 0})
    meta = {s["t"]: s for s in uni["strumenti"]}
    for p in portfolio.get("posizioni", []):  # strumenti in portafoglio fuori universo
        if p["ticker"] not in meta:
            meta[p["ticker"]] = dict(t=p["ticker"], nome=p.get("nome", p["ticker"]), classe=p.get("classe", "Azione"),
                                     gruppo=p.get("gruppo", "Altri in portafoglio"), area=p.get("area", ""),
                                     settore=p.get("settore", ""), bench=p.get("bench", "ACWI"), ue=True, extra=True)
    held = {p["ticker"] for p in portfolio.get("posizioni", [])}
    tickers = list(meta)
    themes_cfg = load_json(ROOT / "fa_themes.json", {})
    extras = list(dict.fromkeys(uni.get("benchmark_extra", []) + uni.get("cambi", [])
                                + [th["etf"] for th in themes_cfg.get("temi", [])] + ["SPY"]
                                + list(themes_cfg.get("fattori_macro", {}).values())))
    extra_quotes = [t for t, _, _ in themes_cfg.get("apertura", [])] + list(themes_cfg.get("lista_movimenti", {}))
    client = None
    equities = [t for t in tickers if meta[t]["classe"] == "Azione"]

    # ------------------------------------------------ 1. ricerca
    if snapshot and snapshot.exists():
        with gzip.open(snapshot, "rt", encoding="utf-8") if snapshot.suffix == ".gz" else snapshot.open(encoding="utf-8") as fh:
            snap = json.load(fh)
    else:
        client = Client()
        snap = collect(tickers, extras, news_tickers=sorted(set(equities) | held),
                       fundamentals_tickers=equities, now=now, client=client, extra_quotes=extra_quotes)
        if save_snapshot:
            with gzip.open(save_snapshot, "wt", encoding="utf-8") as fh:
                json.dump(snap, fh)
    series, quotes, funds, macro = snap["serie"], snap["quote"], snap["fondamentali"], snap["macro"]
    news = snap["notizie"]
    now = datetime.fromisoformat(snap["generato"]) if snapshot else now

    def bench_of(t):
        b = meta.get(t, {}).get("bench", "ACWI")
        return b if b in series else "ACWI"

    # ------------------------------------------------ 2. analisi
    fund_scores = A.fundamental_scores({t: meta[t].get("settore", "") for t in equities if t in series}, quotes, funds)
    bonds = [t for t in tickers if meta[t]["classe"] in ("ETF obbligazionario", "Monetario") and t in series]
    yields = {t: (quotes.get(t) or {}).get("dividendYield") for t in tickers}
    carry = A.percentile_scores({t: yields.get(t) for t in bonds}, True)
    rows, gaps = {}, dict(snap.get("gap", {}))
    for t in tickers:
        s = series.get(t)
        if not s:
            continue
        tm = A.tech_metrics(s["c"])
        if not tm:
            gaps[f"analisi {t}"] = "storico troppo breve"
            continue
        m = meta[t]
        b = series.get(bench_of(t))
        rel3 = rel6 = beta = corr = None
        if b and bench_of(t) != t:
            rel3 = A.relative(s["c"], b["c"], s["d"], b["d"], 63)
            rel6 = A.relative(s["c"], b["c"], s["d"], b["d"], 126)
            beta, corr = A.beta_corr(*A.align_returns(s["d"], s["c"], b["d"], b["c"]))
        items = A.news_for(t, m["nome"], news, now)
        sent, npos, nneg = A.sentiment(items)
        q = quotes.get(t) or {}
        fs = fund_scores.get(t) or {}
        rows[t] = dict(tm=tm, rel3=rel3, rel6=rel6, beta=beta, corr=corr, news=items, sent=sent,
                       npos=npos, nneg=nneg, q=q, f=funds.get(t) or {}, fs=fs, carry=carry.get(t),
                       earn=A.days_until(q.get("earningsTimestamp"), now))

    # ------------------------------------------------ 3. confronto: collaudo storico, regime, strategie
    tc = time.time()
    calib_path = state / "cache" / "calibrazione.json"
    cal_cache = load_json(calib_path, {})
    if cal_cache.get("giorno") == now.date().isoformat() and cal_cache.get("versione") == VERSION:
        table = cal_cache["tabella"]
    else:
        calendar = series.get("ACWI", series.get("SPY"))["d"]
        table = D.calibrate({t: series[t] for t in rows}, meta, bench_of, calendar)
        calib_path.parent.mkdir(parents=True, exist_ok=True)
        calib_path.write_text(json.dumps(dict(giorno=now.date().isoformat(), versione=VERSION, tabella=table)), encoding="utf-8")
    t_cal = time.time() - tc
    reg = D.regime(series, macro, [t for t in rows if D.FAMILY.get(meta[t]["classe"]) == "azionario"])
    # forza relativa: percentile del composito dentro la famiglia, come nel collaudo
    fams = {}
    for t, r in rows.items():
        fams.setdefault(D.FAMILY.get(meta[t]["classe"], "altro"), {})[t] = r["tm"]["composito"]
    strength = {}
    for fam, vals in fams.items():
        strength.update(D.percentiles(vals) if len(vals) >= 8 else {t: 50.0 for t in vals})

    # ------------------------------------------------ 4. decisione
    port_weights = {}
    pre = P.analyze(portfolio, series, meta, {}, profile, D.target_allocation(profile)) if held else None
    if pre:
        port_weights = {p["t"]: p["peso"] for p in pre["posizioni"]}
    results = []
    for t, r in rows.items():
        m, tm, fs, q, f = meta[t], r["tm"], r["fs"], r["q"], r["f"]
        fam = D.FAMILY.get(m["classe"], "altro")
        strat = D.choose_strategy(series[t]["c"], profile.get("rischio", "medio"))
        # opportunità
        forza = strength[t]
        parts = [(forza, 0.55)]
        if fs.get("fondamentale") is not None:
            parts.append((fs["fondamentale"], 0.30))
        elif r["carry"] is not None:
            parts.append((r["carry"], 0.25))
        if r["news"]:
            parts.append((r["sent"], 0.15 if len(r["news"]) >= 3 else 0.07))
        opp = sum(v * w for v, w in parts) / sum(w for _, w in parts)
        setup = 0
        if tm["rsi14"] is not None:
            if tm["rsi14"] < 40 and tm["prezzo"] > (tm["sma200"] or 1e18):
                setup = 6
            elif tm["rsi14"] > 76:
                setup = -6
        opp = A.clamp(opp + setup)
        # salute
        hp = [(tm["trend"], 0.35), (tm["stabilita"], 0.25), (tm["momentum"], 0.2)]
        if fs.get("qualita") is not None:
            hp.append((fs["qualita"], 0.2))
        health = sum(v * w for v, w in hp) / sum(w for _, w in hp)
        fit, fit_notes = D.profile_fit(profile, m, tm, yields.get(t))
        radj = D.regime_adjustment(reg["etichetta"], fam)
        sadj = 0
        if strat:
            sadj = 5 if strat["investita_ora"] else -5
        score = A.clamp(0.42 * opp + 0.30 * health + 0.28 * fit + radj + sadj)
        w = port_weights.get(t)
        max_w = profile.get("max_peso_fondo_diversificato", 0.5) if m.get("diversificato") else profile.get("max_peso_posizione", 0.1)
        dec, why = D.decide(score, t in held, w, max_w, fit,
                            bool(strat and not strat["investita_ora"]), m.get("ue", True), m.get("equivalente_ue"))
        cal = D.lookup(table, fam, forza)
        lv = D.levels(tm, f.get("targetMeanPrice") if (f.get("numberOfAnalystOpinions") or 0) >= 3 else None, cal)
        # confidenza: dati disponibili e concordanza delle componenti
        comps = [forza, health, fit] + ([fs["fondamentale"]] if fs.get("fondamentale") is not None else [])
        spread = max(comps) - min(comps)
        completeness = (1 if fs.get("fondamentale") is not None or fam != "azionario" else 0.6) * (1 if cal else 0.7)
        conf = "alta" if spread < 30 and completeness >= 1 else "media" if spread < 50 and completeness >= 0.6 else "bassa"
        pro, contro = reasons(m, tm, r, fs, strat, reg, radj, lv)
        risks = risk_flags(tm, r, fs, q)
        results.append(dict(
            t=t, nome=m["nome"], classe=m["classe"], gruppo=m["gruppo"], area=m.get("area", ""), settore=m.get("settore", ""),
            ue=m.get("ue", True), equivalente_ue=m.get("equivalente_ue"), in_portafoglio=t in held, peso=w,
            valuta=series[t].get("valuta"), prezzo=series[t]["p"][-1], seduta=series[t]["d"][-1],
            giudizio=dec, motivo=why, punteggio=round(score, 1), forza_relativa=round(forza, 1), opportunita=round(opp, 1), salute=round(health, 1),
            salute_etichetta=A.label_health(health), adeguatezza=round(fit, 1), note_profilo=fit_notes,
            confidenza=conf, aggiustamento_regime=radj, aggiustamento_strategia=sadj,
            tecnico={k: (round(v, 5) if isinstance(v, float) else v) for k, v in tm.items()},
            relativo_3m=r["rel3"], relativo_6m=r["rel6"], beta=r["beta"], correlazione=r["corr"],
            fondamentali=fund_view(q, f, fs), rendimento_cedola=yields.get(t), carry=r["carry"],
            notizie=[dict(titolo=n["titolo"], url=n["url"], fonte=n["fonte"], data=n["data"]) for n in r["news"][:8]],
            sentiment=r["sent"], notizie_pos=r["npos"], notizie_neg=r["nneg"], giorni_trimestrale=r["earn"],
            strategia=strat, probabilita=cal, livelli=lv, ingresso=D.entry_plan(dec, tm, strat),
            pro=pro, contro=contro, rischi=risks, bench=bench_of(t)))

    # confronto tra pari: posizione nel gruppo e alternativa migliore
    by_group = {}
    for x in results:
        by_group.setdefault(x["gruppo"], []).append(x)
    for g, xs in by_group.items():
        xs.sort(key=lambda x: -x["punteggio"])
        for i, x in enumerate(xs):
            x["rango_gruppo"] = f"{i + 1}/{len(xs)}"
            alt = next((y for y in xs if y["t"] != x["t"] and y["ue"] and y["punteggio"] > x["punteggio"] + 5
                        and y["adeguatezza"] >= 50), None)
            x["alternativa"] = dict(t=alt["t"], nome=alt["nome"], punteggio=alt["punteggio"], giudizio=alt["giudizio"]) if alt else None
    results.sort(key=lambda x: -x["punteggio"])
    judg = {x["t"]: dict(giudizio=x["giudizio"], punteggio=x["punteggio"], salute=x["salute"]) for x in results}

    # ------------------------------------------------ 5. portafoglio
    target = D.target_allocation(profile)
    port = P.analyze(portfolio, series, meta, judg, profile, target) if (held or portfolio.get("liquidita_eur")) else None
    plan = P.rebalance_plan(port, results, profile, meta) if port else []
    if port:
        for p in port["posizioni"]:
            x = next((r for r in results if r["t"] == p["t"]), None)
            if x:
                p["alternativa"] = x["alternativa"]
                p["livelli"] = x["livelli"]

    # ------------------------------------------------ 6. registro e verifica
    ledger_path = state / "storico" / "giudizi.jsonl"
    records = L.load(ledger_path)
    today_rows = [dict(base=x["seduta"], emesso=now.isoformat()[:16], t=x["t"], dec=x["giudizio"], s=x["punteggio"],
                       pb=(x["probabilita"] or {}).get("p_x60"), px=series[x["t"]]["c"][-1], bench=x["bench"],
                       port=x["in_portafoglio"]) for x in results]
    records, added = L.append(ledger_path, records, today_rows)
    verified = L.verify(records, series, bench_of)
    summary = L.summarize(verified)
    recent = sorted((v for v in verified if "r5" in v), key=lambda v: (v["base"], v["t"]), reverse=True)[:400]

    # ------------------------------------------------ 7. dati per la pagina
    chart = {}
    for x in results:
        s = series[x["t"]]
        chart[x["t"]] = dict(d=s["d"][-260:], c=[round(v, 4) for v in s["c"][-260:]],
                             w=[round(v, 4) for v in s["c"][::5][-260:]], wd=s["d"][::5][-260:])
    for b in set(x["bench"] for x in results):
        if b not in chart and b in series:
            s = series[b]
            chart[b] = dict(d=s["d"][-260:], c=[round(v, 4) for v in s["c"][-260:]], w=[], wd=[])
    macro_view = []
    for sid, (label, unit) in FRED.items():
        pts = macro.get(sid)
        if pts:
            macro_view.append(dict(id=sid, nome=label, unita=unit, valore=pts[-1][1], data=pts[-1][0],
                                   un_anno_fa=next((v for d, v in pts if d >= str(int(pts[-1][0][:4]) - 1) + pts[-1][0][4:]), None),
                                   serie=[p for p in pts[-260:]]))
    for t, label in (("EURUSD=X", "Cambio EUR/USD"), ("FTSEMIB.MI", "FTSE MIB")):
        s = series.get(t)
        if s:
            macro_view.append(dict(id=t, nome=label, unita="", valore=s["p"][-1], data=s["d"][-1],
                                   un_anno_fa=s["p"][-253] if len(s["p"]) > 253 else None,
                                   serie=[[d, v] for d, v in zip(s["d"][-260:], s["p"][-260:])]))
    alerts = build_alerts(results, port)
    ts = time.time()
    try:
        scanner = fa_scanner.run(snap, meta, results, state, now, client=client)
    except Exception as exc:  # lo scanner non deve impedire la pubblicazione delle decisioni
        import traceback
        traceback.print_exc()
        scanner = None
        gaps["scanner"] = f"{type(exc).__name__}: {exc}"[:240]
    t_scan = time.time() - ts
    data = dict(
        versione=VERSION, generato=now.isoformat(), durata_s=round(time.time() - t0, 1), calibrazione_s=round(t_cal, 1),
        profilo=profile, allocazione_obiettivo=target, regime=reg, macro=macro_view, strumenti=results,
        grafici=chart, portafoglio=port, scanner=scanner, scanner_s=round(t_scan, 1), piano=plan, allerte=alerts,
        notizie=[dict(titolo=n["titolo"], url=n["url"], fonte=n["fonte"], data=n["data"], tickers=n.get("tickers", []))
                 for n in news if not n.get("tickers")][:60],
        collaudo=table, verifica=dict(riepilogo=summary, recenti=recent, registrati=len(records), aggiunti_oggi=added),
        fonti=snap.get("fonti", {}), gap=gaps, revisione_ai=load_json(state / "dashboard" / "ai-review.json", None),
    )
    site.mkdir(parents=True, exist_ok=True)
    return data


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


def reasons(m, tm, r, fs, strat, reg, radj, lv):
    pro, contro = [], []

    def add(cond, good, bad):
        if cond is None:
            return
        (pro if cond else contro).append(good if cond else bad)
    dev = tm["prezzo"] / tm["sma200"] - 1 if tm["sma200"] else None
    if dev is not None:
        add(dev > 0, f"Trend positivo: {pct(dev)} sopra la media a 200 sedute",
            f"Trend negativo: {pct(dev)} rispetto alla media a 200 sedute")
    if tm["r12m"] is not None and abs(tm["r12m"]) > 0.03:
        add(tm["r12m"] > 0, f"Rendimento a 12 mesi {pct(tm['r12m'])}", f"Rendimento a 12 mesi {pct(tm['r12m'])}")
    if r["rel6"] is not None and abs(r["rel6"]) > 0.03:
        add(r["rel6"] > 0, f"Batte il suo benchmark di {pct(r['rel6'])} in 6 mesi",
            f"Resta indietro rispetto al benchmark di {pct(r['rel6'])} in 6 mesi")
    if fs.get("valutazione") is not None:
        v = fs["valutazione"]
        if v >= 65:
            pro.append(f"Multipli più bassi del {v:.0f}% dei confronti (settore o universo)")
        elif v <= 30:
            contro.append(f"Multipli più alti del {100 - v:.0f}% dei confronti: valutazione impegnativa")
    if fs.get("qualita") is not None:
        if fs["qualita"] >= 65:
            pro.append("Redditività e solidità di bilancio sopra la media")
        elif fs["qualita"] <= 30:
            contro.append("Redditività o solidità di bilancio sotto la media")
    if fs.get("crescita") is not None:
        if fs["crescita"] >= 65:
            pro.append("Ricavi e utili in crescita più della media")
        elif fs["crescita"] <= 30:
            contro.append("Crescita di ricavi e utili debole")
    up = fs.get("potenziale_analisti")
    if up is not None:
        add(up > 0.08, f"Prezzo obiettivo medio degli analisti {pct(up)} sopra il prezzo",
            f"Prezzo obiettivo medio degli analisti {pct(up)} rispetto al prezzo")
    if r["carry"] is not None and r["carry"] >= 65:
        pro.append(f"Rendimento distribuito tra i più alti della categoria ({r['q'].get('dividendYield', 0):.1f}%)")
    if len(r["news"]) >= 3 and abs(r["sent"] - 50) >= 10:
        add(r["sent"] > 50, f"Tono delle notizie recenti favorevole ({len(r['news'])} titoli)",
            f"Tono delle notizie recenti sfavorevole ({len(r['news'])} titoli)")
    if strat:
        add(strat["investita_ora"], f"La strategia più adatta ({strat['scelta']}) è investita",
            f"La strategia più adatta ({strat['scelta']}) è fuori dal mercato")
    if radj:
        add(radj > 0, f"Il regime di mercato ({reg['etichetta'].lower()}) favorisce questa classe",
            f"Il regime di mercato ({reg['etichetta'].lower()}) penalizza questa classe")
    return pro, contro


def risk_flags(tm, r, fs, q):
    out = []
    if tm["vol1a"] > 0.35:
        out.append(f"Volatilità elevata: {tm['vol1a'] * 100:.0f}% annuo")
    if tm["dd_max_1a"] < -0.25:
        out.append(f"Ribasso massimo nell'ultimo anno {pct(tm['dd_max_1a'], 0)}")
    if tm["rsi14"] is not None and tm["rsi14"] > 75:
        out.append(f"Ipercomprato nel breve (RSI {tm['rsi14']:.0f})")
    if tm["rsi14"] is not None and tm["rsi14"] < 25:
        out.append(f"Ipervenduto nel breve (RSI {tm['rsi14']:.0f}): possibili movimenti bruschi")
    if r["earn"] is not None and 0 <= r["earn"] <= 10:
        out.append(f"Trimestrale tra {r['earn']:.0f} giorni")
    if (r["f"].get("debtToEquity") or 0) > 200:
        out.append(f"Debito elevato (debito/patrimonio {r['f']['debtToEquity']:.0f}%)")
    if r["nneg"] >= 3:
        out.append(f"{r['nneg']} segnali negativi nei titoli delle notizie recenti")
    return out


def build_alerts(results, port):
    out = []
    for x in results:
        tm = x["tecnico"]
        held = x["in_portafoglio"]
        if held and x["giudizio"] in ("Vendi", "Alleggerisci"):
            out.append(dict(livello="alto", t=x["t"], testo=f"{x['nome']}: giudizio {x['giudizio']} (punteggio {x['punteggio']:.0f})"))
        if tm["r1s"] is not None and abs(tm["r1s"]) > max(0.07, 2.5 * tm["vol60"] * math.sqrt(5 / 252)):
            out.append(dict(livello="alto" if held else "medio", t=x["t"],
                            testo=f"{x['nome']}: movimento anomalo in una settimana {pct(tm['r1s'])}"))
        if held and x["giorni_trimestrale"] is not None and 0 <= x["giorni_trimestrale"] <= 7:
            out.append(dict(livello="medio", t=x["t"], testo=f"{x['nome']}: trimestrale tra {x['giorni_trimestrale']:.0f} giorni"))
        lv = x["livelli"]
        if held and lv["invalidazione"] and lv["rischio_pct"] and (tm["prezzo"] / lv["invalidazione"] - 1) < 0.2 * abs(lv["rischio_pct"]):
            out.append(dict(livello="alto", t=x["t"], testo=f"{x['nome']}: vicino al livello di invalidazione"))
    if port and port.get("concentrazione", {}).get("prima") and port["concentrazione"]["prima"] > 0.25:
        out.append(dict(livello="medio", t=None, testo=f"Una posizione pesa {port['concentrazione']['prima'] * 100:.0f}% del portafoglio"))
    order = {"alto": 0, "medio": 1}
    return sorted(out, key=lambda a: order.get(a["livello"], 2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", type=Path, required=True)
    ap.add_argument("--site", type=Path, required=True)
    ap.add_argument("--snapshot", type=Path)
    ap.add_argument("--save-snapshot", type=Path)
    ap.add_argument("--plain", action="store_true", help="scrive data.json in chiaro (solo uso locale)")
    args = ap.parse_args()
    data = run(args.state, args.site, args.snapshot, args.save_snapshot)
    import fa_page
    fa_page.publish(data, args.site, plain=args.plain)
    print(json.dumps(dict(strumenti=len(data["strumenti"]), gap=len(data["gap"]), durata_s=data["durata_s"],
                          regime=data["regime"]["etichetta"], registrati=data["verifica"]["registrati"]), ensure_ascii=False))


if __name__ == "__main__":
    main()
