"""Andamento del portafoglio: valore dei titoli e costo di carico giorno per giorno.

Due fonti, in quest'ordine:
1. la ricostruzione dalle operazioni di Trade Republic (config/carico.json -> "storia": quantità e costo per ISIN
   dopo ogni giorno con operazioni), valorizzata con i prezzi storici in euro delle serie del ciclo;
2. il registro giornaliero storico/valore.jsonl che ogni ciclo aggiorna (valore dei titoli, liquidità, costo),
   per i giorni dopo l'ultima operazione importata o quando la ricostruzione manca.
Un titolo senza quotazioni nelle serie del ciclo (quasi sempre uno già venduto) si valuta con i prezzi delle sue
operazioni (acquisti e vendite), interpolati tra una e l'altra: così il suo guadagno o la sua perdita entra nel
rendimento. Escluderlo, come si faceva prima, lasciava fuori proprio le posizioni chiuse in perdita.

Rendimento (indice base 100, "time-weighted" come per i fondi):
- con il conto ricostruito dal CSV (liquidità giorno per giorno, versamenti e prelievi): è il rendimento del CONTO,
  titoli più liquidità, al netto di commissioni, Tobin, imposte e bollo, che escono dalla liquidità; i versamenti
  e i prelievi non lo spostano. È il numero da confrontare con il passivo;
- senza: la variazione dei prezzi (rettificati) dei titoli che avevi il giorno prima, al lordo dei costi.
Nei giorni presi dal registro dei cicli il flusso si stima con la variazione del costo di carico.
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


def xirr(flows, end: str, value: float) -> float | None:
    """Rendimento annuo ponderato per i versamenti (tasso interno): flows = [[giorno, versamento netto]], value = valore
    del conto a «end». È quanto ha reso ogni euro versato per il tempo in cui è rimasto nel conto, al netto di tutto."""
    fl = [(date.fromisoformat(d), float(v)) for d, v in flows if v]
    if not fl or value <= 0:
        return None
    e = date.fromisoformat(end)

    def npv(r):
        return value - sum(v * (1 + r) ** ((e - d).days / 365.25) for d, v in fl)
    lo, hi = -0.99, 10.0
    if npv(lo) * npv(hi) > 0:
        return None
    for _ in range(200):
        m = (lo + hi) / 2
        lo, hi = (m, hi) if npv(m) > 0 else (lo, m)
    return round((lo + hi) / 2, 5)


def serie(carico: dict, isin_ticker: dict, prices: dict, log: list, max_points=600, bench=None, min_conto=1000.0, dal_profilo=None) -> dict:
    """carico: config/carico.json; isin_ticker: {ISIN: ticker}; prices: {ticker: {giorno: prezzo in euro}};
    log: righe di storico/valore.jsonl; bench: (ticker, nome, {giorno: prezzo}) dell'ETF di confronto; dal_profilo: giorno da cui esiste il profilo.
    Restituisce dict(punti=[[giorno, valore, costo, indice, indice_confronto]], eventi=[[giorno, delta_costo]], ...)
    oppure None."""
    storia = (carico or {}).get("storia") or []
    pts, esclusi, rets, stimati, crets = [], {}, {}, set(), {}
    conto = (carico or {}).get("conto") or {}
    giorni = (conto.get("giorni") or []) if storia else []
    if storia:
        ev_days = [d for d, _ in storia]
        start = ev_days[0]
        days = sorted({d for t in set(isin_ticker.values()) for d in (prices.get(t) or {}) if d >= start})
        obs = (carico or {}).get("prezzi") or {}
        isin_ticker, prices = dict(isin_ticker), dict(prices)
        held_isins = {i for _, comp in storia for i in comp}
        open_isins = set(storia[-1][1])
        # titoli senza serie: una serie costante a 1, il prezzo lo danno le operazioni (rapporto qui sotto)
        for isin in held_isins:
            t = isin_ticker.get(isin)
            if (t and prices.get(t)) or not obs.get(isin):
                continue
            key = "~" + isin
            isin_ticker[isin], prices[key] = key, {d: 1.0 for d in sorted(set(days) | {d for d, _ in obs[isin]}) if d >= obs[isin][0][0]}
            stimati.add(isin)
        days = sorted(set(days) | {d for k in stimati for d in prices["~" + k]} | ({d for d, *_ in giorni} if giorni else set()))
        days = [d for d in days if d >= start]
        px_days = {t: sorted(v) for t, v in prices.items()}

        def raw(t, day):
            ds = px_days.get(t)
            if not ds:
                return None
            k = bisect_right(ds, day) - 1
            return prices[t][ds[k]] if k >= 0 else None
        # ancoraggio ai prezzi effettivi: le serie sono rettificate (dividendi, frazionamenti, raggruppamenti, cambio)
        # e non coincidono con il prezzo pagato. Per ogni titolo il rapporto prezzo dell'operazione / quotazione si
        # calcola a ogni acquisto o vendita e si interpola tra un'operazione e l'altra; per le posizioni ancora aperte
        # vale 1 all'ultima quotazione. Così il valore dei titoli coincide con la cassa del conto a ogni operazione.
        # Senza operazioni importate (carico.json precedente) resta la vecchia correzione di scala.
        anchors = {}
        for isin in held_isins:
            t = isin_ticker.get(isin)
            if not t:
                continue
            r = [(d, float(v) / raw(t, d)) for d, v in obs.get(isin) or [] if v and raw(t, d)]  # scala finale
            if r and isin in open_isins and not t.startswith("~") and px_days.get(t) and px_days[t][-1] > r[-1][0]:
                r.append((px_days[t][-1], 1.0))
            if r:
                anchors[isin] = ([d for d, _ in r], [x for _, x in r])
        scale = {}
        for d, comp in storia:
            for isin, (q, cost) in comp.items():
                t = isin_ticker.get(isin)
                if isin in scale or isin in anchors or not t or not q:
                    continue
                p0 = raw(t, d)
                if p0:
                    f = cost / q / p0
                    scale[isin] = f if (f > 2.5 or f < 0.4) else 1.0

        def ratio(isin, day):
            if isin not in anchors:
                return scale.get(isin, 1.0)
            ds, xs = anchors[isin]
            k = bisect_right(ds, day) - 1
            if k < 0:
                return xs[0]
            if k + 1 >= len(ds):
                return xs[-1]
            w = (date.fromisoformat(day) - date.fromisoformat(ds[k])).days / ((date.fromisoformat(ds[k + 1]) - date.fromisoformat(ds[k])).days or 1)
            return xs[k] + (xs[k + 1] - xs[k]) * w

        splits = (carico or {}).get("frazionamenti") or {}

        def px(t, day, isin=None):
            """Prezzo per unità della quantità storica di quel giorno (prima di un frazionamento le quote erano meno)."""
            p = raw(t, day)
            if p is None:
                return None
            m = 1.0
            if isin in anchors:  # prezzi delle operazioni e serie rettificate sono sulla scala finale
                for d, f in splits.get(isin) or []:
                    if d > day:
                        m *= f
            return p * ratio(isin, day) * m
        g_days = [g[0] for g in giorni]

        def cash_at(day):
            k = bisect_right(g_days, day) - 1
            return giorni[k][2] if k >= 0 else 0.0

        def flows_between(d0, d1):  # versamenti e prelievi nei giorni (d0, d1]
            return sum(g[1] for g in giorni[bisect_right(g_days, d0):bisect_right(g_days, d1)])
        prev, prev_acc = None, None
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
            v = c = 0.0
            for isin, (q, cost) in comp.items():
                t = isin_ticker.get(isin)
                p = px(t, day, isin) if t else None
                if p is None:
                    esclusi[isin] = (t or isin).lstrip("~")
                    continue
                v += q * p
                c += cost
            if giorni:  # conto intero: titoli + liquidità; i versamenti del giorno non sono rendimento
                acc = v + cash_at(day)
                if prev and prev_acc and prev_acc > 1:
                    crets[day] = (acc - flows_between(prev, day)) / prev_acc - 1
                prev_acc = acc
            prev = day
            if c > 0:
                pts.append([day, round(v, 2), round(c, 2)] + ([round(v + cash_at(day), 2), round(flows_between("", day), 2)] if giorni else []))
    last = pts[-1][0] if pts else ""
    from_log = False
    for r in sorted(log or [], key=lambda r: r.get("d", "")):
        if r.get("d", "") > last and r.get("titoli"):
            # solo tra due righe del registro: il passaggio dalla ricostruzione al registro cambia il perimetro
            # (il registro conta anche i titoli senza quotazioni storiche) e non è un rendimento
            if from_log and pts[-1][1] and pts[-1][2] is not None and r.get("costo") is not None:
                rets[r["d"]] = (r["titoli"] - (r["costo"] - pts[-1][2])) / pts[-1][1] - 1
                if giorni and len(pts[-1]) > 3 and pts[-1][3]:  # conto: la liquidità non rende, nessun flusso noto
                    crets[r["d"]] = rets[r["d"]] * pts[-1][1] / pts[-1][3]
            liq = r.get("liquidita") if r.get("liquidita") is not None else (cash_at(r["d"]) if giorni else 0)
            pts.append([r["d"], r["titoli"], r.get("costo")] + ([round(r["titoli"] + liq, 2), pts[-1][4] if pts and len(pts[-1]) > 4 else None] if giorni else []))
            from_log = True
    # si parte dall'inizio dell'investimento continuo: un buco di più di 90 giorni senza titoli valorizzati
    # (es. qualche operazione di prova anni prima) taglia tutto ciò che viene prima, confronto compreso
    for i in range(len(pts) - 1, 0, -1):
        if (date.fromisoformat(pts[i][0]) - date.fromisoformat(pts[i - 1][0])).days > 90:
            pts = pts[i:]
            break
    # con il conto ricostruito si parte dal primo giorno con almeno «min_conto» euro: su poche decine di euro una
    # commissione di 1 € vale il 2% e il rendimento percentuale di quel periodo non dice nulla
    if giorni:
        k = next((i for i, p in enumerate(pts) if len(p) > 3 and (p[3] or 0) >= min_conto), None)
        if k:
            pts = pts[k:]
    if len(pts) < 2:
        return None
    idx = 100.0
    bp = bench[2] if bench else {}
    bd = sorted(bp)
    b0 = None
    use = crets if giorni else rets
    last_day = None
    for i, p in enumerate(pts):
        if i:  # tutti i giorni tra il punto precedente e questo (i punti sono già un sottoinsieme dei giorni)
            for d in sorted(x for x in use if last_day < x <= p[0]):
                idx *= 1 + use[d]
        last_day = p[0]
        k = bisect_right(bd, p[0]) - 1
        bv = bp[bd[k]] if k >= 0 else None
        if bv and b0 is None:
            b0 = bv
        extra = p[3:]
        del p[3:]
        p += [round(idx, 3), round(100 * bv / b0, 3) if bv and b0 else None] + extra
    riepilogo = riepilogo_conto(conto, pts) if giorni else None
    if riepilogo and bd:  # gli stessi versamenti, negli stessi giorni, nel confronto: la differenza in euro
        a = lambda d: bp[bd[max(0, bisect_right(bd, d) - 1)]]
        if a(pts[-1][0]):
            riepilogo["passivo_stessi_versamenti"] = round(sum(v / a(d) for d, v in conto.get("flussi") or []) * a(pts[-1][0]), 2)
    da_profilo = None
    p0 = next((p for p in reversed(pts) if dal_profilo and p[0] < dal_profilo), None)
    if p0 and p0[4] and pts[-1][4]:
        da_profilo = dict(dal=dal_profilo, conto=round(pts[-1][3] / p0[3] - 1, 5), confronto=round(pts[-1][4] / p0[4] - 1, 5))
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
                stimati=len(stimati), metodo="conto" if giorni else "titoli", conto=riepilogo, da_profilo=da_profilo,
                liquidita=(log[-1].get("liquidita") if log else None))


def riepilogo_conto(conto: dict, pts: list) -> dict | None:
    """Risultato vero del conto dall'inizio: valore oggi (titoli + liquidità) meno versamenti netti, rendimento annuo
    ponderato per i versamenti e i costi pagati (commissioni, Tobin, imposte, bollo)."""
    last = pts[-1]
    if len(last) < 7 or last[5] is None:
        return None
    versato = float(conto.get("versamenti_netti") or 0)
    return dict(valore=last[5], versato=round(versato, 2), guadagno=round(last[5] - versato, 2), al=last[0],
                rendimento_annuo=xirr(conto.get("flussi") or [], last[0], last[5]), costi=conto.get("costi") or {})


# confronto: lo stesso passivo dello stress test (fa_backtest) con i pesi dell'allocazione del profilo
MIX = {"Azioni": ["SWDA.MI", "VWCE.DE"], "Obbligazioni": ["SEGA.MI", "IEAC.MI"],
       "Materie prime e oro": ["SGLD.MI", "PHAU.MI"], "Liquidità e monetario": ["XEON.MI"]}


def registra_allocazione(state: Path, day: str, alloc: dict) -> list:
    """Storia delle allocazioni del profilo (storico/allocazioni.jsonl): una riga per ogni cambio. Serve a confrontare il
    conto con i pesi in vigore in ogni periodo: senza, cambiare il profilo riscriverebbe tutto il passato del confronto."""
    path = state / "storico" / "allocazioni.jsonl"
    rows = sorted((r for r in read_log(path) if r.get("d") and r.get("allocazione")), key=lambda r: r["d"])
    if not rows or rows[-1]["allocazione"] != alloc:
        rows = [r for r in rows if r["d"] != day] + [dict(d=day, allocazione=alloc)]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return rows


def mix_index(alloc: dict, prices: dict, start: str = "", storia=None) -> tuple | None:
    """alloc: {classe: percentuale}; prices: {ticker: {giorno: prezzo in euro}}. Indice (base 100) del portafoglio
    passivo ribilanciato all'inizio di ogni mese e a ogni cambio di profilo. `storia`: righe di registra_allocazione;
    prima della prima riga valgono i pesi della prima. Restituisce (nome, {giorno: valore}) oppure None."""
    def pesi(al):
        legs = {}
        for cls, w in al.items():
            t = next((t for t in MIX.get(cls, []) if prices.get(t)), None)
            if w and t:
                legs[t] = legs.get(t, 0) + w / 100
            elif w and cls != "Liquidità e monetario":
                return None
        tot = sum(legs.values())
        return {t: w / tot for t, w in legs.items()} if tot > 0 else None
    storia = storia or [dict(d="", allocazione=alloc)]
    fasi = [(r["d"], pesi(r["allocazione"])) for r in storia]
    if any(not l for _, l in fasi):
        return None
    tutti = {t for _, l in fasi for t in l}
    first = max(min(prices[t]) for t in tutti)
    days = sorted({d for t in tutti for d in prices[t] if d >= max(first, start)})
    last = {}
    for t in tutti:  # ultimo prezzo noto fino al primo giorno
        ds = [d for d in prices[t] if d <= days[0]] if days else []
        last[t] = prices[t][max(ds)] if ds else None
    out, val, units, stato = {}, 100.0, {}, None
    for d in days:
        for t in tutti:
            if d in prices[t]:
                last[t] = prices[t][d]
        if any(v is None for v in last.values()):
            continue
        if units:
            val = sum(u * last[t] for t, u in units.items())
        k = max((j for j, (g, _) in enumerate(fasi) if g <= d), default=0)
        if (d[:7], k) != stato:  # ribilanciamento mensile o nuovo profilo
            units = {t: val * w / last[t] for t, w in fasi[k][1].items()}
            stato = (d[:7], k)
        out[d] = round(val, 4)
    short = {"Azioni": "azioni mondo", "Obbligazioni": "obbligazioni", "Materie prime e oro": "oro", "Liquidità e monetario": "monetario"}
    nome = lambda al: ", ".join(f"{al[c]:.0f}% {short.get(c, c.lower())}" for c in al if al[c])
    prima = "".join(f"; fino al {date.fromisoformat(b['d']).strftime('%d/%m/%Y')} {nome(a['allocazione'])}" for a, b in zip(storia, storia[1:]))
    return "Mix del profilo: " + nome(alloc) + prima, out
