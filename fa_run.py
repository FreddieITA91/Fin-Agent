"""Ciclo completo FinAgent. Ogni motore riceve solo l'uscita del precedente:

  ricerca (fa_research, fa_scanner)  ->  analisi (fa_analysis: misure)  ->  confronto (fa_compare: pari, passato,
  strategie, regime)  ->  decisione (fa_decision: giudizio per strumento)  ->  consulente (fa_advisor: portafoglio
  modello)  ->  registro (fa_ledger)  ->  pagina (fa_page)

Uso:
  python fa_run.py --state ../fin-agent-state --site site            # ciclo completo con rete
  python fa_run.py --state ... --site site --snapshot snap.json      # riusa un'istantanea (sviluppo)
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import fa_advisor as Adv
import fa_analysis as A
import fa_compare as C
import fa_decision as D
import fa_ledger as L
import fa_portfolio as P
import fa_scanner
from fa_research import FRED, Client, collect

ROOT = Path(__file__).resolve().parent
VERSION = "4.2.0"


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def segna_disponibilita(meta, gruppi, elenco):
    """Segna in meta gli strumenti che il broker non offre («disponibile»: False) e l'indice seguito dagli ETF gemelli.
    elenco: contenuto di config/non_disponibili.json, {"strumenti": [...]} oppure direttamente la lista; ogni voce è un
    ISIN o un ticker, da solo o come {"isin": ..., "ticker": ..., "nota": ...}. Restituisce le voci non riconosciute."""
    norm = lambda v: str(v or "").strip().upper()
    for g in gruppi or []:
        codici = {norm(i) for i in g["isin"]}
        for m in meta.values():
            if norm(m.get("isin")) in codici:
                m["indice"] = g["indice"]
    voci = elenco.get("strumenti") if isinstance(elenco, dict) else elenco
    ignote = []
    for v in voci or []:
        codici = {norm(v.get("isin")), norm(v.get("ticker"))} if isinstance(v, dict) else {norm(v)}
        codici.discard("")
        trovati = [m for t, m in meta.items() if codici & {norm(t), norm(m.get("isin"))}]
        for m in trovati:
            m["disponibile"] = False
        if codici and not trovati:
            ignote.append("/".join(sorted(codici)))
    return ignote


def pct(x, d=1):
    return f"{x * 100:+.{d}f}%" if x is not None else "n.d."


def run(state: Path, site: Path, snapshot: Path | None = None, save_snapshot: Path | None = None, now=None):
    t0 = time.time()
    now = now or datetime.now(timezone.utc)
    uni = load_json(ROOT / "fa_universe.json", {})
    profile = dict(D.DEFAULT_PROFILE, **load_json(state / "config" / "profilo.json", {}))
    portfolio = load_json(state / "config" / "portafoglio.json", {"posizioni": [], "liquidita_eur": 0})
    rett = load_json(state / "config" / "liquidita.json", None)  # {"liquidita_eur": 5000, "data": "2026-12-13"}
    if rett and rett.get("liquidita_eur") is not None and str(rett.get("data") or "") >= str(portfolio.get("aggiornato") or ""):
        portfolio["liquidita_eur"] = float(rett["liquidita_eur"])  # vale finché un estratto più recente non la sostituisce
        rett["applicata"] = True
    elif rett:
        rett["applicata"] = False
    pmc = load_json(state / "config" / "prezzi_medi.json", {})  # {ISIN o ticker: prezzo medio in euro}
    profile["_minusvalenze"] = load_json(state / "config" / "minusvalenze.json", []) or []  # zainetto fiscale (dal broker)
    profile["_minusvalenze_fonte"] = "manuale" if profile["_minusvalenze"] else None
    carico = (load_json(state / "config" / "carico.json", {}) or {}).get("posizioni", {})  # dal CSV delle operazioni
    for p in portfolio.get("posizioni", []):
        v = pmc.get(p.get("isin") or "") or pmc.get(p.get("ticker") or "")
        c = carico.get(p.get("isin") or "") or {}
        if v and not p.get("prezzo_medio"):
            p["prezzo_medio_eur"] = float(v)  # inserito a mano: ha la precedenza
        elif c.get("prezzo_medio_eur") and not p.get("prezzo_medio"):
            p["prezzo_medio_eur"] = c["prezzo_medio_eur"]
            p.setdefault("data_acquisto", c.get("dal"))
        if c.get("dividendi_eur"):
            p["dividendi_eur"] = c["dividendi_eur"]
    meta = {s["t"]: s for s in uni["strumenti"]}
    for p in portfolio.get("posizioni", []):  # strumenti in portafoglio fuori universo
        if p["ticker"] not in meta:
            meta[p["ticker"]] = dict(t=p["ticker"], nome=p.get("nome", p["ticker"]), classe=p.get("classe", "Azione"),
                                     gruppo=p.get("gruppo", "Altri in portafoglio"), area=p.get("area", ""),
                                     settore=p.get("settore", ""), bench=p.get("bench", "ACWI"), ue=p.get("ue", True), extra=True,
                                     diversificato=bool(p.get("diversificato")))
    for p in portfolio.get("posizioni", []):  # l'ISIN dell'estratto conto prevale
        if p.get("isin"):
            meta[p["ticker"]]["isin"] = p["isin"]
    try:
        ignote = segna_disponibilita(meta, uni.get("stesso_indice"), load_json(state / "config" / "non_disponibili.json", {}))
        avviso_nd = f"non trovati nell'universo: {', '.join(ignote)}" if ignote else None
    except ValueError as exc:  # file scritto a mano: un errore di sintassi non deve fermare il ciclo, ma va mostrato
        segna_disponibilita(meta, uni.get("stesso_indice"), [])
        avviso_nd = f"file non leggibile, elenco ignorato: {exc}"
    if not profile["_minusvalenze"]:  # zainetto ricostruito dalle vendite del CSV delle operazioni
        import fa_fisco
        car = load_json(state / "config" / "carico.json", {}) or {}
        vend = car.get("vendite")
        if vend:
            ric = float(((car.get("conto") or {}).get("costi") or {}).get("ricalcoli_imposte") or 0)
            zv = fa_fisco.zainetto_da_vendite(vend, {m["isin"]: m for m in meta.values() if m.get("isin")}, now.date(), ricalcoli=ric)
            profile["_minusvalenze"], profile["_minusvalenze_fonte"] = zv.pop("minusvalenze"), "operazioni"
            profile["_zainetto_verifica"] = zv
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
                       fundamentals_tickers=equities, now=now, client=client, extra_quotes=extra_quotes,
                       intraday_tickers=sorted(held))
        if save_snapshot:
            with gzip.open(save_snapshot, "wt", encoding="utf-8") as fh:
                json.dump(snap, fh)
    t_research = time.time() - t0
    series, quotes, funds, macro = snap["serie"], snap["quote"], snap["fondamentali"], snap["macro"]
    news = snap["notizie"]
    now = datetime.fromisoformat(snap["generato"]) if snapshot else now

    def bench_of(t):
        b = meta.get(t, {}).get("bench", "ACWI")
        return b if b in series else "ACWI"

    timing = {"ricerca": t_research}
    gaps = dict(snap.get("gap", {}))
    if avviso_nd:
        gaps["config/non_disponibili.json"] = avviso_nd

    # ------------------------------------------------ 2. analisi: solo misure
    tc = time.time()
    rows, agaps = A.run(snap, meta, bench_of, now)
    gaps.update(agaps)
    timing["analisi"] = time.time() - tc

    # ------------------------------------------------ 3. confronto: pari, passato, strategie, regime
    tc = time.time()
    comp = C.run(series, meta, rows, macro, bench_of, profile.get("rischio", "medio"),
                 state / "cache" / "calibrazione.json", f"{now.date().isoformat()}|{VERSION}|{len(rows)}")
    table, reg = comp["tabella"], comp["regime"]
    timing["confronto"] = time.time() - tc

    # ------------------------------------------------ 4. decisione: giudizio per strumento
    tc = time.time()
    target = Adv.target_allocation(profile)
    pre = P.analyze(portfolio, series, meta, {}, profile, target, quotes) if held else None
    port_weights = {p["t"]: p["peso"] for p in pre["posizioni"]} if pre else {}
    try:  # pesi del punteggio ricalibrati dalla sera (entro limiti stretti); senza file restano quelli di partenza
        import fa_giornata
        D.PESI = fa_giornata.carica_pesi(state, D.PESI_BASE)
    except Exception as exc:  # noqa: BLE001
        D.PESI = dict(D.PESI_BASE)
        gaps["pesi"] = f"{type(exc).__name__}: {exc}"[:240]
    results = D.run(rows, comp, meta, profile, held, port_weights)
    judg = {x["t"]: dict(giudizio=x["giudizio"], punteggio=x["punteggio"], salute=x["salute"]) for x in results}
    timing["decisione"] = time.time() - tc

    # ------------------------------------------------ 5. consulente: portafoglio modello
    tc = time.time()
    port = P.analyze(portfolio, series, meta, judg, profile, target, quotes) if (held or portfolio.get("liquidita_eur")) else None
    if port:
        port["aggiornamento"] = dict(aggiornato=portfolio.get("aggiornato"), fonte=portfolio.get("fonte"),
                                     variazioni=portfolio.get("variazioni"), da_verificare=portfolio.get("da_verificare") or [],
                                     importazione=load_json(state / "storico" / "importazione.json", None), rettifica=rett,
                                     movimenti=load_json(state / "storico" / "importazione_movimenti.json", None))
        for p in port["posizioni"]:
            x = next((r for r in results if r["t"] == p["t"]), None)
            if x:
                p["alternativa"] = x["alternativa"]
                p["livelli"] = x["livelli"]
    Adv.TUNING_PATH = tuning_path(state)
    last = (load_json(state / "storico" / "ultimo_ciclo.json", None) or {}).get("attuale") or {}
    uscenti = {t for t, p in (last.get("modello") or {}).items() if p.get("ruolo") in ("Satellite", "Base azionaria")}
    advice = Adv.build(results, series, meta, profile, target, reg, port, now.date(), uscenti=uscenti, revisione=last.get("revisione"))
    roles = {p["t"]: p["ruolo"] for p in advice["portafoglio"]}
    final = {o["t"]: o["decisione"] for o in advice["portafoglio"] + advice["fuori_modello"]}
    for x in results:
        x["consulente"] = roles.get(x["t"])
        x["decisione"] = final.get(x["t"])  # vale più del giudizio: None se lo strumento è solo in osservazione
    isin = lambda t: (meta.get(t) or {}).get("isin")
    for coll in (results, advice["portafoglio"], advice["fuori_modello"], advice["scartati"],
                 [o for f in (advice.get("piano") or {}).get("fasi", []) for o in f["ordini"]],
                 (port or {}).get("posizioni", [])):
        for x in coll:
            x["isin"] = isin(x["t"])
    try:  # checkpoint: data della prossima revisione e simulazione di una quota di azioni diversa (nulla viene applicato)
        import fa_checkpoint
        cfg_ck = load_json(state / "config" / "checkpoint.json", None)
        prova = profile if not cfg_ck or fa_checkpoint.controlla(cfg_ck) else fa_checkpoint.profilo_di_prova(profile, cfg_ck.get("simula_profilo"))
        checkpoint = fa_checkpoint.build(
            cfg_ck, now.date(), target,
            lambda al: Adv.build(results, series, meta, dict(prova), al, reg, port, now.date(), uscenti=uscenti, revisione=advice.get("revisione")), advice, port, meta)
    except Exception as exc:  # noqa: BLE001 — anche un file scritto a mano con un errore non deve fermare il ciclo
        checkpoint = dict(errori=[f"{type(exc).__name__}: {exc}"[:200]])
    timing["consulente"] = time.time() - tc

    news_since = novita(state / "storico" / "ultimo_ciclo.json", now.date().isoformat(), advice, results, reg, now.isoformat()[:19])

    # ------------------------------------------------ 6. registro e verifica
    ledger_path = state / "storico" / "giudizi.jsonl"
    records = L.load(ledger_path)
    today_rows = [dict(base=x["seduta"], emesso=now.isoformat()[:16], t=x["t"], dec=x["giudizio"], s=x["punteggio"],
                       pb=(x["probabilita"] or {}).get("p_x60"), px=series[x["t"]]["c"][-1], bench=x["bench"],
                       port=x["in_portafoglio"], mod=x["t"] in roles) for x in results]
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
    # grafici in riga del portafoglio, in euro: posizioni e strumenti che il modello propone di comprare
    spark = {}
    for t in {p["t"] for p in (port or {}).get("posizioni", [])} | set(roles):
        if t in series:
            sp = P.sparkline(series[t], series, (snap.get("intraday") or {}).get(t))
            if sp:
                spark[t] = dict(sp, v=P.performance(series[t], series))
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
    alerts = build_alerts(results, port, series)
    ts = time.time()
    try:
        scanner = fa_scanner.run(snap, meta, state, now, client=client)
    except Exception as exc:  # lo scanner non deve impedire la pubblicazione delle decisioni
        import traceback
        traceback.print_exc()
        scanner = None
        gaps["scanner"] = f"{type(exc).__name__}: {exc}"[:240]
    timing["ricerca_scanner"] = time.time() - ts
    data = dict(
        versione=VERSION, generato=now.isoformat(), durata_s=round(time.time() - t0, 1),
        profilo=profile, allocazione_obiettivo=target, regime=reg, macro=macro_view, strumenti=results,
        grafici=chart, andamenti=spark, portafoglio=port, scanner=scanner, consulente=advice, checkpoint=checkpoint, allerte=alerts, novita=news_since, studio_attivo=load_json(ROOT / "fa_studio_attivo.json", None), repo_stato=os.environ.get("FA_STATE_REPOSITORY") or None,
        taratura=load_tuning(profile.get("rischio", "medio"), Adv.TUNING_PATH),
        motori={k: round(v, 1) for k, v in timing.items()},
        notizie=[dict(titolo=n["titolo"], url=n["url"], fonte=n["fonte"], data=n["data"], tickers=n.get("tickers", []))
                 for n in news if not n.get("tickers")][:60],
        collaudo=table, verifica=dict(riepilogo=summary, recenti=recent, registrati=len(records), aggiunti_oggi=added),
        fonti=snap.get("fonti", {}), gap=gaps, revisione_ai=load_json(state / "dashboard" / "ai-review.json", None),
    )
    try:  # scheda fiscale: plus/minusvalenze latenti e realizzate, zainetto, bollo, imposte del piano
        import fa_fisco
        data["fisco"] = fa_fisco.scheda(port, meta, profile, load_json(state / "config" / "carico.json", {}) or {},
                                        ((advice or {}).get("piano") or {}).get("fisco"), now.date())
    except Exception as exc:  # noqa: BLE001
        gaps["fisco"] = f"{type(exc).__name__}: {exc}"[:240]
    try:  # andamento del portafoglio: ricostruzione dalle operazioni + registro giornaliero dei cicli
        import fa_andamento
        fa_andamento.log_today(state, now.date().isoformat(), port)
        carico_all = load_json(state / "config" / "carico.json", {}) or {}
        i2t = {m["isin"]: t for t, m in meta.items() if m.get("isin")}
        tks = {t for t in i2t.values() if t in series}
        # confronto: un portafoglio passivo con l'allocazione del profilo (stesso rischio), ribilanciato ogni mese;
        # se mancano le serie, la base azionaria del modello
        allocazioni = fa_andamento.registra_allocazione(state, now.date().isoformat(), target)
        mix = fa_andamento.mix_index(target, {t: Adv.eur_prices(series, t, 2000) for ts in fa_andamento.MIX.values() for t in ts if t in series},
                                     storia=allocazioni)
        if mix:
            bench = ("MIX", mix[0], mix[1])
        else:
            bt = next((p["t"] for p in advice["portafoglio"] if p["ruolo"] == "Base azionaria" and p["t"] in series),
                      next((t for t in ("VHVE.MI", "SWDA.MI") if t in series), None))
            bench = (bt, (meta.get(bt) or {}).get("nome") or bt, Adv.eur_prices(series, bt, 2000)) if bt else None
        data["andamento"] = fa_andamento.serie(carico_all, i2t, {t: Adv.eur_prices(series, t, 2000) for t in tks},
                                               fa_andamento.read_log(state / "storico" / "valore.jsonl"), bench=bench, dal_profilo=allocazioni[0]["d"])
    except Exception as exc:  # noqa: BLE001
        gaps["andamento"] = f"{type(exc).__name__}: {exc}"[:240]
    try:  # costi e rotazione per anno; come dividere un versamento con il piano di accumulo (senza commissioni)
        import fa_costi
        car_c = load_json(state / "config" / "carico.json", {}) or {}
        costi = fa_costi.riepilogo(car_c) or {}
        dep = sorted(v for d, v in (car_c.get("conto") or {}).get("flussi", []) if v >= 50 and d >= (now.date() - timedelta(days=365)).isoformat())
        tipico = max(100.0, round(dep[len(dep) // 2] / 50) * 50) if dep else 500.0
        costi["versamento"] = fa_costi.ripartisci_versamento((advice or {}).get("portafoglio") or [], tipico)
        costi["ordine_minimo"] = Adv.ordine_minimo(profile)
        data["costi"] = costi
    except Exception as exc:  # noqa: BLE001
        gaps["costi"] = f"{type(exc).__name__}: {exc}"[:240]
    try:  # educazione finanziaria: catalogo delle fonti (una volta a settimana) e appunti del consiglio
        import fa_educazione
        if os.environ.get("FA_EDUCAZIONE", "1") != "0":
            fa_educazione.update_catalog(state)
        data["educazione"] = fa_educazione.load(state)
    except Exception as exc:  # noqa: BLE001
        gaps["educazione"] = f"{type(exc).__name__}: {exc}"[:240]
    try:  # consiglio delle AI: apre una sessione ogni due settimane (solo file, nessuna chiamata esterna)
        import fa_consiglio
        (state / "storico").mkdir(parents=True, exist_ok=True)  # decisioni di oggi, per la valutazione del consiglio
        (state / "storico" / "piano_corrente.json").write_text(
            json.dumps(fa_consiglio.piano_corrente(data), ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
        if os.environ.get("FA_CONSIGLIO", "1") != "0":
            fa_consiglio.maybe_open(state, data, now.date(), force=os.environ.get("FA_CONSIGLIO") == "apri")
        data["consiglio"] = fa_consiglio.summary(state, os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"))
    except Exception as exc:
        gaps["consiglio"] = f"{type(exc).__name__}: {exc}"[:240]
    try:  # giornata: rapporto del mattino o bilancio della sera, registro dei fattori e ricalibrazione dei pesi
        import fa_giornata
        oggi = now.astimezone(__import__("zoneinfo").ZoneInfo("Europe/Rome")).date().isoformat()
        gp = state / "storico" / "giornata.json"
        G = load_json(gp, None) or {}
        fz = os.environ.get("FA_FASE") or fa_giornata.fase(now)
        if fz == "sera":
            G["sera"] = fa_giornata.sera(data, results, series, oggi)
            G["sera"]["fattori_registrati"] = fa_giornata.registra_fattori(state, oggi, results)
            G["pesi"] = fa_giornata.ricalibra(state, series, D.PESI_BASE, oggi)
        else:
            G["mattina"] = fa_giornata.mattina(data, results)
        G[fz]["quando"] = now.isoformat()[:16]
        G["ultima"] = fz
        G.setdefault("pesi", load_json(state / "storico" / "pesi_auto.json", None))
        G["pesi_in_uso"] = D.PESI
        gp.parent.mkdir(parents=True, exist_ok=True)
        gp.write_text(json.dumps(G, ensure_ascii=False, indent=1) + "\n")
        data["giornata"] = G
    except Exception as exc:  # noqa: BLE001
        gaps["giornata"] = f"{type(exc).__name__}: {exc}"[:240]
    try:  # notifiche operative sull'app Android (Firebase): solo ciò che è nuovo rispetto al ciclo precedente
        import fa_notifiche
        if os.environ.get("FA_NOTIFICHE", "1") != "0":
            data["notifiche"] = fa_notifiche.invia(state, data)
            for e in data["notifiche"]["errori"][:1]:
                gaps["notifiche"] = e
    except Exception as exc:  # noqa: BLE001
        gaps["notifiche"] = f"{type(exc).__name__}: {exc}"[:240]
    site.mkdir(parents=True, exist_ok=True)
    return data


def novita(path, today, advice, results, reg, stamp=None):
    """Confronto con il ciclo precedente (di un altro giorno): modello, decisioni, ordini, regime; una voce per strumento.
    Per ciò che è posseduto o nel modello conta solo la decisione del consulente: se il giudizio dello strumento da solo
    cambia ma la decisione no, non è una novità. Il giudizio si confronta solo per gli strumenti in osservazione.
    Lo stato di oggi si salva in storico/ultimo_ciclo.json; rieseguire il ciclo lo stesso giorno
    confronta sempre con l'ultimo giorno diverso."""
    rel = {x["t"] for x in results if x["in_portafoglio"] or x.get("consulente") or x["giudizio"] == "Compra"}
    now = dict(data=today, regime=reg["etichetta"],
               revisione=advice.get("revisione"),
               modello={p["t"]: dict(peso=p["peso"], ruolo=p["ruolo"], nome=p["nome"]) for p in advice["portafoglio"]},
               giudizi={x["t"]: [x["giudizio"], x["nome"]] for x in results if x["t"] in rel},
               decisioni={o["t"]: dict(o["decisione"], nome=o["nome"]) for o in advice["portafoglio"] + advice["fuori_modello"]},
               ordini=sorted(f"{o['tipo']}|{o['t']}" for f in (advice.get("piano") or {}).get("fasi", [])[:1] for o in f["ordini"]))
    saved = load_json(path, None) or {}
    prev = saved.get("precedente") if saved.get("attuale", {}).get("data") == today else saved.get("attuale")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(attuale=now, precedente=prev, ciclo=stamp), ensure_ascii=False), encoding="utf-8")
    if not prev:
        return None
    pm, nm = prev.get("modello", {}), now["modello"]
    voci = {}

    def add(tipo, t, nome, testo):
        if t in voci:
            voci[t]["testo"] += "; " + testo
        else:
            voci[t] = dict(tipo=tipo, t=t, nome=nome, testo=testo)

    def label(d):
        return f"«{d['etichetta']}»" + (f" ({d['quando'][0].lower()}{d['quando'][1:]})" if d.get("quando") else "")
    for t in sorted(nm.keys() - pm.keys()):
        add("entra", t, nm[t]["nome"], f"entra nel modello come {nm[t]['ruolo'].lower()} ({nm[t]['peso'] * 100:.0f}%)")
    for t in sorted(pm.keys() - nm.keys()):
        add("esce", t, pm[t]["nome"], "esce dal modello")
    for t in sorted(nm.keys() & pm.keys()):
        d = nm[t]["peso"] - pm[t]["peso"]
        if abs(d) >= 0.02:
            add("peso", t, nm[t]["nome"], f"peso {pm[t]['peso'] * 100:.0f}% → {nm[t]['peso'] * 100:.0f}%")
    nd, pd = now["decisioni"], prev.get("decisioni") or {}
    for t, d in nd.items():
        old = pd.get(t)
        # la fase conta solo per le vendite: quella degli acquisti si sposta con la liquidità disponibile
        if old and (old["etichetta"] != d["etichetta"] or (d["codice"] == "vendi" and old.get("fase") != d.get("fase"))):
            add("decisione", t, d["nome"], f"decisione {label(old)} → {label(d)}")
        elif not old and t in voci:  # entra ora, o il ciclo precedente non salvava ancora le decisioni
            add("decisione", t, d["nome"], f"decisione {label(d)}")
    pg = prev.get("giudizi", {})
    for t, (g, nome) in now["giudizi"].items():
        if t in pg and pg[t][0] != g and t not in nd:
            add("giudizio", t, nome, f"in osservazione, giudizio {pg[t][0]} → {g}")
    items = list(voci.values())
    new_orders = sorted(set(now["ordini"]) - set(prev.get("ordini", [])))
    return dict(dal=prev["data"], regime=[prev.get("regime"), now["regime"]] if prev.get("regime") != now["regime"] else None,
                voci=items[:40], ordini_nuovi=[dict(tipo=o.split("|")[0], t=o.split("|")[1]) for o in new_orders])


def tuning_path(state):
    """Taratura più recente: quella mensile nello stato privato, altrimenti quella pubblicata con il codice."""
    cands = [p for p in (state / "taratura" / "fa_tuning.json", ROOT / "fa_tuning.json") if p.exists()]
    if not cands:
        return ROOT / "fa_tuning.json"
    return max(cands, key=lambda p: (load_json(p, {}).get("generato", ""), p == cands[0]))


def load_tuning(risk, path):
    """Sintesi dello stress test per il livello di rischio del profilo (senza le curve degli altri profili)."""
    tun = load_json(path, None)
    if not tun or risk not in tun.get("profili", {}):
        return None
    out = {k: v for k, v in tun.items() if k != "profili"}
    out["profilo"] = risk
    out.update(tun["profili"][risk])
    out["altri_profili"] = {r: dict(scelti=v["scelti"], metriche=v["periodo_intero"]["tarati"]["metriche"])
                            for r, v in tun["profili"].items()}
    out["verifica"] = load_porta(path.parent, ROOT)  # porta_statistica della taratura resta intatta
    return out


def load_porta(*dirs):
    """Esito della porta statistica (fa_verifica.py) per la pagina: per ogni configurazione, se passa le quattro prove e
    l'estremo inferiore del differenziale annuo (punti) in ciascuna. None se la verifica non è mai stata eseguita."""
    for d in dirs:
        rep = load_json(Path(d) / "fa_verifica.json", None)
        if rep and rep.get("configurazioni"):
            cfg = {k: dict(passa=v["passa_porta"], attrito_passa=(v.get("attrito") or {}).get("passa_porta"),
                           vinte_puntuali=v.get("prove_vinte_puntuali"),
                           estremi={n: p["porta"]["estremo_inf"] for n, p in v["prove"].items()})
                   for k, v in rep["configurazioni"].items()}
            return dict(generato=rep.get("generato"), dati=rep.get("dati"), varianti=len(rep.get("varianti", [])),
                        varianti_che_passano=rep.get("varianti_che_passano"), varianti_4_su_4_puntuali=rep.get("varianti_4_su_4_puntuali"),
                        livello=rep.get("criteri", {}).get("quantile"), configurazioni=cfg)
    return None


def volume_alert(s):
    """Volumi dell'ultima seduta rispetto alla mediana delle 50 precedenti e movimento in deviazioni standard."""
    v, c = s.get("v") or [], s.get("c") or []
    if len(v) < 61 or len(c) < 62 or not v[-1]:
        return None
    base = sorted(x for x in v[-51:-1] if x)
    if len(base) < 30:
        return None
    ratio = v[-1] / base[len(base) // 2]
    rets = [c[i] / c[i - 1] - 1 for i in range(len(c) - 61, len(c) - 1)]
    m = sum(rets) / len(rets)
    sd = (sum((r - m) ** 2 for r in rets) / (len(rets) - 1)) ** 0.5
    r1 = c[-1] / c[-2] - 1
    return dict(rapporto=ratio, r1=r1, z=r1 / sd if sd else 0.0, data=s["d"][-1])


def build_alerts(results, port, series=None):
    out = []
    for x in results:  # volumi anomali sulle posizioni possedute: un segnale per controllare le notizie, non per comprare o vendere
        if not x["in_portafoglio"] or not series or x["t"] not in series:
            continue
        va = volume_alert(series[x["t"]])
        if va and va["rapporto"] >= 3:
            strong = abs(va["z"]) >= 2.5
            out.append(dict(livello="alto" if strong and va["r1"] < 0 else "medio", t=x["t"], tipo="volumi",
                            testo=f"{x['nome']}: volumi {va['rapporto']:.1f} volte la media"
                                  + (f" con {'ribasso' if va['r1'] < 0 else 'rialzo'} {pct(va['r1'])} ({abs(va['z']):.1f} volte la variazione tipica)" if strong else f", prezzo {pct(va['r1'])}")
                                  + " nella seduta del " + va["data"] + ": controlla le notizie prima di decidere"))
    for x in results:
        tm = x["tecnico"]
        held = x["in_portafoglio"]
        if held and x["giudizio"] in ("Vendi", "Alleggerisci"):
            d = x.get("decisione")
            out.append(dict(livello="alto", t=x["t"], testo=f"{x['nome']}: da controllare, {x.get('motivo') or 'punteggio %.0f' % x['punteggio']}"
                            + (f"; decisione: {d['etichetta']}" if d else "")))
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
