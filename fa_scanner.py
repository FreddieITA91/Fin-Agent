"""Scanner quotidiano del mattino: apertura, temi più seguiti, temi sensibili al periodo, maggiori movimenti,
trimestrali, dividendi, giudizi degli analisti e notizie classificate per evento.

Lavora sull'istantanea raccolta da fa_research (nessuna richiesta di rete propria, salvo lo storico mensile
per la stagionalità, aggiornato una volta al mese) e conserva in stato la cronologia dell'attenzione per tema.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean, median, pstdev

ROOT = Path(__file__).resolve().parent

EVENTS = {
    "Giudizi degli analisti": ["upgrade", "upgrades", "upgraded", "downgrade", "downgrades", "downgraded", "price target",
                               "initiates", "initiated", "raises target", "cuts target", "overweight", "underweight",
                               "outperform", "underperform", "promosso", "bocciato", "target price"],
    "Fusioni e acquisizioni": ["acquire", "acquires", "acquisition", "merger", "merge", "takeover", "buyout", "to buy",
                               "deal to buy", "bid for", "OPA", "OPS", "fusione", "acquisizione", "acquisisce", "offerta pubblica",
                               "stake in"],
    "Risultati e previsioni": ["earnings", "quarterly", "results", "revenue", "profit", "guidance", "outlook", "forecast",
                               "beats", "misses", "trimestrale", "conti", "ricavi", "utile", "bilancio", "semestrale"],
    "Dividendi e riacquisti": ["dividend", "dividends", "buyback", "repurchase", "dividendo", "dividendi", "cedola",
                               "riacquisto", "buy back", "payout"],
    "Banche centrali e macro": ["fed", "federal reserve", "ecb", "bce", "rate hike", "rate cut", "inflation", "inflazione",
                                "cpi", "payrolls", "jobs report", "gdp", "pil", "unemployment", "disoccupazione", "pmi",
                                "retail sales", "deficit", "powell", "lagarde"],
    "Regole, cause e indagini": ["lawsuit", "sues", "sued", "probe", "investigation", "antitrust", "fined",
                                 "regulator", "regulators", "SEC", "indagine", "multa", "sanzione", "tribunale", "court"],
    "Geopolitica e commercio": ["war", "guerra", "sanctions", "sanzioni", "tariff", "tariffs", "dazi", "election",
                                "elezioni", "russia", "ukraine", "ucraina", "israel", "iran", "taiwan", "trade war", "ceasefire"],
}
NAME_STOP = {"general", "american", "united", "international", "global", "first", "bank", "banca", "group", "energy",
             "the", "royal", "national", "capital", "financial", "holdings", "industries", "technologies", "systems"}


def words_re(words):
    """Parole intere, senza distinzione di maiuscole; le sigle scritte in maiuscolo (AI, IA, EV, OPA, SEC)
    restano sensibili alle maiuscole per non confonderle con parole comuni (es. la preposizione «ai»)."""
    words = sorted(set(words), key=len, reverse=True)
    exact = [re.escape(w) for w in words if w[:2].isupper()]
    loose = [re.escape(w) for w in words if not w[:2].isupper()]
    alts = ([f"(?-i:{'|'.join(exact)})"] if exact else []) + loose
    return re.compile(r"(?<![\w-])(" + "|".join(alts) + r")(?![\w-])", re.I)


def pretty(name):
    name = re.sub(r"\s+(I|A|B)$", "", (name or "").strip())
    name = re.sub(r"\s+(AG|SE|SA|NV|N\.V\.|S\.p\.A\.|SpA|Inc\.?|Corporation|Corp\.?|plc|PLC)\b\.?", "", name).strip(" ,")
    return name.title() if name.isupper() and len(name) > 4 else name


def clean_name(n):
    n = re.sub(r"\b(inc|corp|corporation|co|company|s\.p\.a\.|spa|n\.v\.|nv|se|sa|s\.a\.|ag|plc|ltd|holding|holdings|group|"
               r"the|class [abc]|aktiengesellschaft|société européenne|ab|asa|oyj)\b\.?", "", n or "", flags=re.I)
    n = re.sub(r"[(),.]", " ", n).strip()
    return re.sub(r"\s+", " ", n)


def name_index(meta, scan_names):
    """Parole chiave (nome pulito) -> ticker, evitando nomi troppo generici."""
    idx = {}
    for t, m in meta.items():
        if m.get("classe") == "Azione":
            idx[t] = clean_name(m["nome"])
    for t, n in scan_names.items():
        idx.setdefault(t, clean_name(n))
    out = {}
    for t, n in idx.items():
        key = n.split(" ")[0] if len(n.split(" ")[0]) >= 5 else n
        if len(key) < 4 or key.lower() in NAME_STOP:
            continue
        out.setdefault(key, t)
    return out, words_re(out.keys()) if out else None


def ts_day(ts):
    try:
        return datetime.fromtimestamp(int(ts), timezone.utc)
    except (TypeError, ValueError, OSError):
        return None


def daily(series, t):
    s = series.get(t)
    if not s or len(s["c"]) < 70:
        return None
    return s


def ret(c, n):
    return c[-1] / c[-1 - n] - 1 if len(c) > n else None


def pct_rank(values):
    items = [(k, v) for k, v in values.items() if v is not None and math.isfinite(v)]
    srt = sorted(v for _, v in items)
    n = len(srt)
    out = {}
    for k, v in items:
        lo = sum(1 for x in srt if x < v)
        eq = sum(1 for x in srt if x == v)
        out[k] = 100 * (lo + eq / 2) / n if n else 50
    return out


# ------------------------------------------------------------------ stagionalità e sensibilità macro

def seasonality_table(monthly, bench_monthly):
    """Per mese di calendario: rendimento medio, extra-rendimento medio sul benchmark, frequenza positiva, anni."""
    m = dict(monthly)
    b = dict(bench_monthly or [])
    keys = [k for k, _ in monthly]
    by = {i: {"r": [], "x": []} for i in range(1, 13)}
    for prev, cur in zip(keys, keys[1:]):
        r = m[cur] / m[prev] - 1
        mon = int(cur[5:7])
        by[mon]["r"].append(r)
        if prev in b and cur in b:
            by[mon]["x"].append(r - (b[cur] / b[prev] - 1))
    out = {}
    for mon, d in by.items():
        if len(d["r"]) < 5:
            continue
        xs = d["x"] or d["r"]
        sd = pstdev(xs) if len(xs) > 1 else 0
        out[mon] = dict(medio=round(mean(d["r"]), 5), extra=round(mean(xs), 5), positivi=round(sum(1 for x in d["r"] if x > 0) / len(d["r"]), 3),
                        batte=round(sum(1 for x in d["x"] if x > 0) / len(d["x"]), 3) if d["x"] else None, anni=len(d["r"]),
                        t=round(mean(xs) / (sd / math.sqrt(len(xs))), 2) if sd > 0 else 0.0)
    return out


def load_seasonality(state, client, tickers, now, fetch=None):
    """Cache mensile in stato: lo storico mensile completo cambia poco e costa una chiamata per ETF."""
    path = state / "cache" / "stagionalita.json"
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        cache = {}
    month = now.strftime("%Y-%m")
    if cache.get("mese") == month and set(tickers) <= set(cache.get("serie", {})) | set(cache.get("gap", {})):
        return cache
    if client is None:
        return cache
    from fa_research import monthly_max
    serie, gap = {}, {}
    for t in tickers:
        try:
            serie[t] = (fetch or monthly_max)(client, t)
        except Exception as exc:  # una serie mancante è una lacuna, non un errore del ciclo
            gap[t] = f"{type(exc).__name__}: {exc}"[:160]
    cache = dict(mese=month, serie=serie, gap=gap)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache), encoding="utf-8")
    return cache


def ols(y, xs):
    """Minimi quadrati con intercetta; risolve le equazioni normali (poche variabili)."""
    n, k = len(y), len(xs) + 1
    X = [[1.0] + [x[i] for x in xs] for i in range(n)]
    A = [[sum(X[r][i] * X[r][j] for r in range(n)) for j in range(k)] for i in range(k)]
    b = [sum(X[r][i] * y[r] for r in range(n)) for i in range(k)]
    for i in range(k):  # eliminazione di Gauss con pivot
        p = max(range(i, k), key=lambda r: abs(A[r][i]))
        if abs(A[p][i]) < 1e-12:
            return None
        A[i], A[p] = A[p], A[i]
        b[i], b[p] = b[p], b[i]
        for r in range(i + 1, k):
            f = A[r][i] / A[i][i]
            for c in range(i, k):
                A[r][c] -= f * A[i][c]
            b[r] -= f * b[i]
    beta = [0.0] * k
    for i in reversed(range(k)):
        beta[i] = (b[i] - sum(A[i][c] * beta[c] for c in range(i + 1, k))) / A[i][i]
    resid = [y[r] - sum(X[r][c] * beta[c] for c in range(k)) for r in range(n)]
    ss_res = sum(e * e for e in resid)
    my = mean(y)
    ss_tot = sum((v - my) ** 2 for v in y) or 1e-12
    return beta, 1 - ss_res / ss_tot


def macro_sensitivity(series, t, factors, market="SPY", days=252, impulse_days=20):
    """Esposizione del tema a tassi, dollaro e petrolio al netto del mercato, e spinta delle ultime 20 sedute."""
    s, m = series.get(t), series.get(market)
    fs = {k: series.get(v) for k, v in factors.items()}
    if not s or not m or not all(fs.values()):
        return None
    maps = {"_m": dict(zip(m["d"], m["c"])), "_s": dict(zip(s["d"], s["c"]))}
    for k, f in fs.items():
        maps[k] = dict(zip(f["d"], f["p"]))
    days_common = [d for d in s["d"][-(days + 1):] if all(d in mp for mp in maps.values())]
    if len(days_common) < 120:
        return None

    def change(k, a, b):
        x0, x1 = maps[k][a], maps[k][b]
        return (x1 - x0) if k == "tassi" else (x1 / x0 - 1)
    y, xm, xf = [], [], {k: [] for k in fs}
    for a, b in zip(days_common, days_common[1:]):
        y.append(maps["_s"][b] / maps["_s"][a] - 1)
        xm.append(maps["_m"][b] / maps["_m"][a] - 1)
        for k in fs:
            xf[k].append(change(k, a, b))
    names = list(fs)
    fit = ols(y, [xm] + [xf[k] for k in names])
    if not fit:
        return None
    beta, r2 = fit
    last, first = days_common[-1], days_common[max(0, len(days_common) - 1 - impulse_days)]
    moves = {k: change(k, first, last) for k in names}
    contrib = {k: beta[2 + i] * moves[k] for i, k in enumerate(names)}
    return dict(beta_mercato=round(beta[1], 2), beta={k: round(beta[2 + i], 4) for i, k in enumerate(names)},
                movimento_20={k: round(v, 4) for k, v in moves.items()}, spinta={k: round(v, 4) for k, v in contrib.items()},
                spinta_totale=round(sum(contrib.values()), 4), r2=round(r2, 3))


# ------------------------------------------------------------------ scanner

def run(snap, meta, results, state, now, client=None, season_fetch=None):
    cfg = json.loads((ROOT / "fa_themes.json").read_text(encoding="utf-8"))
    series, quotes, funds = snap["serie"], snap.get("quote", {}), snap.get("fondamentali", {})
    news = snap.get("notizie", [])
    judg = {r["t"]: r for r in results}
    scan_names = cfg["lista_movimenti"]
    nidx, nre = name_index(meta, scan_names)
    theme_re = {th["id"]: words_re(th["parole"]) for th in cfg["temi"]}
    event_re = {k: words_re(v) for k, v in EVENTS.items()}

    # ---- notizie: temi, eventi, titoli citati
    tagged = []
    for n in news:
        d = datetime.fromisoformat(n["data"])
        title = n["titolo"]
        themes = [k for k, rx in theme_re.items() if rx.search(title)]
        events = [k for k, rx in event_re.items() if rx.search(title)]
        tick = set(n.get("tickers") or [])
        if nre:
            for mt in nre.finditer(title):
                for key, t in nidx.items():
                    if key.lower() == mt.group(1).lower():
                        tick.add(t)
        tagged.append(dict(n, temi=themes, eventi=events, citati=sorted(tick), ore=round((now - d).total_seconds() / 3600, 1)))
    recent24 = [n for n in tagged if n["ore"] <= 24]
    total24 = max(1, len(recent24))

    # ---- cronologia dell'attenzione per tema
    hist_path = state / "scanner" / "temi.jsonl"
    hist = []
    if hist_path.exists():
        hist = [json.loads(x) for x in hist_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    today = now.date().isoformat()

    # ---- stagionalità (cache mensile) e fattori macro
    etfs = sorted({th["etf"] for th in cfg["temi"]} | {"SPY"})
    seas = load_seasonality(state, client, etfs, now, season_fetch)
    spy_m = (seas.get("serie") or {}).get("SPY")
    month = now.month
    next_month = month % 12 + 1

    themes_out = []
    for th in cfg["temi"]:
        t = th["etf"]
        s = daily(series, t)
        q = quotes.get(t, {})
        n24 = [n for n in recent24 if th["id"] in n["temi"]]
        n72 = [n for n in tagged if th["id"] in n["temi"] and n["ore"] <= 72]
        past = [h["n24"] for h in hist if h["tema"] == th["id"] and h["data"] < today][-30:]
        z_news = (len(n24) - mean(past)) / max(pstdev(past), 1.0) if len(past) >= 5 else None
        row = dict(id=th["id"], nome=th["nome"], etf=t, etf_ue=th.get("etf_ue"), notizie24=len(n24), notizie72=len(n72),
                   quota24=round(len(n24) / total24, 4), z_notizie=round(z_news, 2) if z_news is not None else None,
                   giorni_storico=len(past),
                   titoli_notizie=[dict(titolo=n["titolo"], url=n["url"], fonte=n["fonte"], data=n["data"]) for n in sorted(n72, key=lambda n: n["ore"])[:8]])
        if s:
            c, v = s["c"], s["v"]
            lr = [math.log(b / a) for a, b in zip(c[-61:], c[-60:])]
            vd = pstdev(lr) if len(lr) > 10 else 0.01
            r1, r5 = ret(c, 1), ret(c, 5)
            vol_ratio = (mean(v[-5:]) / mean(v[-65:-5])) if len(v) > 70 and mean(v[-65:-5]) > 0 else None
            spy = series.get("SPY")
            rel1m = (c[-1] / c[-22]) / (spy["c"][-1] / spy["c"][-22]) - 1 if spy and len(c) > 22 else None
            row.update(r1=r1, r5=r5, r1m=ret(c, 21), r3m=ret(c, 63), r12m=ret(c, 252), rel1m=rel1m,
                       z1=r1 / vd if vd else 0, z5=r5 / (vd * math.sqrt(5)) if vd else 0, volume_rel=vol_ratio,
                       dal_massimo=c[-1] / max(c[-252:]) - 1, seduta=s["d"][-1],
                       serie=dict(d=s["d"][-130:], c=[round(x, 4) for x in c[-130:]],
                                  b=[round(x, 4) for x in _aligned(series.get("SPY"), s["d"][-130:])]))
            r1m, rw = row["r1m"] or 0, r5 or 0
            row["andamento"] = ("in accelerazione" if r1m > 0 and rw > max(r1m / 4, 0.005) else
                                "in rialzo" if r1m > 0.02 else "in recupero" if r1m <= 0 and rw > 0.01 else
                                "sotto pressione" if rw < -0.02 else "in calo" if r1m < -0.02 else "laterale")
        elif q:
            row.update(r1=(q.get("regularMarketChangePercent") or 0) / 100)
        # stagionalità
        st = None
        if (seas.get("serie") or {}).get(t):
            st = seasonality_table(seas["serie"][t], spy_m if t != "SPY" else None)
            row["stagionalita"] = st
            cur, nxt = st.get(month), st.get(next_month)
            row["stagione_ora"] = cur
            row["stagione_prossimo"] = nxt
        # sensibilità macro
        row["macro"] = macro_sensitivity(series, t, cfg["fattori_macro"])
        # componenti tematiche
        members = []
        for m in th["titoli"]:
            qq = quotes.get(m, {})
            j = judg.get(m)
            if qq or j:
                members.append(dict(t=m, nome=(j or {}).get("nome") or pretty(scan_names.get(m) or qq.get("shortName") or m),
                                    var=(qq.get("regularMarketChangePercent") or 0) / 100 if qq else None,
                                    giudizio=(j or {}).get("giudizio"), punteggio=(j or {}).get("punteggio"), universo=bool(j)))
        row["titoli"] = sorted(members, key=lambda x: -(abs(x["var"]) if x["var"] is not None else 0))
        themes_out.append(row)

    # punteggio di attenzione (percentili tra i temi)
    news_basis = {r["id"]: (r["z_notizie"] if r["z_notizie"] is not None else r["quota24"] * 10) for r in themes_out}
    np_ = pct_rank(news_basis)
    pp = pct_rank({r["id"]: max(abs(r.get("z1") or 0), abs(r.get("z5") or 0)) for r in themes_out if "z1" in r})
    vp = pct_rank({r["id"]: r.get("volume_rel") for r in themes_out if r.get("volume_rel")})
    for r in themes_out:
        parts = [(np_.get(r["id"]), 0.45), (pp.get(r["id"]), 0.30), (vp.get(r["id"]), 0.25)]
        parts = [(v, w) for v, w in parts if v is not None]
        r["attenzione"] = round(sum(v * w for v, w in parts) / sum(w for _, w in parts), 1) if parts else None
        # sensibilità al periodo: stagionalità (statistica t dell'extra-rendimento) e spinta macro rispetto alla volatilità
        sea = r.get("stagione_ora") or {}
        nxt = r.get("stagione_prossimo") or {}
        tsea = (sea.get("t", 0) if now.day <= 20 else nxt.get("t", 0)) or 0
        mac = (r.get("macro") or {}).get("spinta_totale")
        mac_s = max(-1.0, min(1.0, (mac or 0) / 0.03))
        r["periodo"] = round(0.5 * max(-1.0, min(1.0, tsea / 2.5)) + 0.5 * mac_s, 3)

    # salva la cronologia di oggi (una riga per tema e giorno)
    if not any(h["data"] == today for h in hist):
        hist_path.parent.mkdir(parents=True, exist_ok=True)
        with hist_path.open("a", encoding="utf-8") as fh:
            for r in themes_out:
                fh.write(json.dumps(dict(data=today, tema=r["id"], n24=r["notizie24"], r1=r.get("r1")), separators=(",", ":")) + "\n")

    # ---- apertura
    opening = []
    for t, name, grp in cfg["apertura"]:
        q = quotes.get(t)
        if q and q.get("regularMarketPrice") is not None:
            opening.append(dict(t=t, nome=name, gruppo=grp, prezzo=q.get("regularMarketPrice"),
                                var=(q.get("regularMarketChangePercent") or 0) / 100, ora=ts_day(q.get("regularMarketTime")).isoformat() if q.get("regularMarketTime") else None))

    # ---- maggiori movimenti (universo + lista ampliata, solo azioni ed ETF con volumi)
    pool = []
    for t in set(meta) | set(scan_names):
        q = quotes.get(t)
        if not q or q.get("regularMarketChangePercent") is None or q.get("quoteType") not in ("EQUITY", "ETF"):
            continue
        avgv = q.get("averageDailyVolume3Month") or 0
        vol = q.get("regularMarketVolume") or 0
        hi, lo, px = q.get("fiftyTwoWeekHigh"), q.get("fiftyTwoWeekLow"), q.get("regularMarketPrice")
        j = judg.get(t)
        pool.append(dict(t=t, nome=(j or {}).get("nome") or pretty(scan_names.get(t) or q.get("shortName") or t),
                         var=q["regularMarketChangePercent"] / 100, prezzo=px, valuta=q.get("currency"),
                         volume_rel=round(vol / avgv, 2) if avgv else None, cap=q.get("marketCap"),
                         area="USA" if "." not in t else ("Italia" if t.endswith(".MI") else "Europa"),
                         massimo52=bool(hi and px and px >= hi * 0.995), minimo52=bool(lo and px and px <= lo * 1.005),
                         giudizio=(j or {}).get("giudizio"), universo=bool(j), tipo=q.get("quoteType")))
    eq = [p for p in pool if p["tipo"] == "EQUITY"]
    movers = dict(
        rialzi=sorted(eq, key=lambda p: -p["var"])[:12], ribassi=sorted(eq, key=lambda p: p["var"])[:12],
        volumi=sorted([p for p in pool if (p["volume_rel"] or 0) >= 1.5], key=lambda p: -p["volume_rel"])[:12],
        massimi=[p for p in pool if p["massimo52"]][:20], minimi=[p for p in pool if p["minimo52"]][:20],
        italia=sorted([p for p in eq if p["area"] == "Italia"], key=lambda p: -abs(p["var"]))[:10],
        usa_yahoo={k: v[:12] for k, v in (snap.get("screener") or {}).items()})

    # ---- trimestrali
    upcoming, recent = [], []
    for t in set(meta) | set(scan_names):
        q = quotes.get(t) or {}
        if q.get("quoteType") != "EQUITY":
            continue
        ev = (funds.get(t) or {}).get("eventi") or {}
        stamps = [x for x in (ev.get("trimestrale") or []) if x] + [x for x in (q.get("earningsTimestamp"), q.get("earningsTimestampStart")) if x]
        name = (judg.get(t) or {}).get("nome") or pretty(scan_names.get(t) or q.get("shortName") or t)
        for ts in sorted(set(stamps)):
            d = ts_day(ts)
            if not d:
                continue
            days = (d - now).total_seconds() / 86400
            if 0 <= days <= 10 or (-0.6 <= days < 0 and d.date() == now.date()):
                upcoming.append(dict(t=t, nome=name, data=d.isoformat(), giorni=round(days, 1),
                                     stimata=bool(q.get("isEarningsDateEstimate") or ev.get("trimestrale_stimata")),
                                     eps_atteso=ev.get("eps_atteso"), ricavi_attesi=ev.get("ricavi_attesi"),
                                     giudizio=(judg.get(t) or {}).get("giudizio"), universo=t in judg))
                break
            if -5 <= days < 0:
                last = (ev.get("storico_utili") or [None])[-1]
                s = series.get(t)
                react = None
                if s:
                    i = max((k for k, dd in enumerate(s["d"]) if dd < d.date().isoformat()), default=None)
                    if i is not None and i < len(s["c"]) - 1:
                        react = s["c"][-1] / s["c"][i] - 1
                if react is None and days > -1.5:
                    react = (q.get("regularMarketChangePercent") or 0) / 100
                recent.append(dict(t=t, nome=name, data=d.isoformat(), sorpresa=(last or {}).get("sorpresa"),
                                   eps=(last or {}).get("eps"), atteso=(last or {}).get("atteso"), reazione=react,
                                   giudizio=(judg.get(t) or {}).get("giudizio"), universo=t in judg))
    upcoming.sort(key=lambda x: x["data"])
    recent.sort(key=lambda x: x["data"], reverse=True)

    # ---- dividendi
    divs = []
    for t in set(meta) | set(scan_names):
        q = quotes.get(t) or {}
        ev = (funds.get(t) or {}).get("eventi") or {}
        ex = ts_day(ev.get("stacco") or q.get("exDividendDate"))
        pay = ts_day(ev.get("pagamento") or q.get("dividendDate"))
        if not ex:
            continue
        days = (ex - now).total_seconds() / 86400
        if -3 <= days <= 30:
            divs.append(dict(t=t, nome=(judg.get(t) or {}).get("nome") or pretty(scan_names.get(t) or q.get("shortName") or t),
                             stacco=ex.date().isoformat(), giorni=round(days, 1), pagamento=pay.date().isoformat() if pay else None,
                             rendimento=q.get("dividendYield"), importo_annuo=q.get("dividendRate") or q.get("trailingAnnualDividendRate"),
                             valuta=q.get("currency"), payout=(funds.get(t) or {}).get("payoutRatio"),
                             giudizio=(judg.get(t) or {}).get("giudizio"), universo=t in judg))
    divs.sort(key=lambda x: x["stacco"])
    div_news = [n for n in tagged if "Dividendi e riacquisti" in n["eventi"] and n["ore"] <= 72][:15]

    # ---- giudizi degli analisti (strutturati, ultimi 5 giorni)
    analysts = []
    for t, f in funds.items():
        for a in ((f.get("eventi") or {}).get("analisti") or []):
            d = ts_day(a.get("data"))
            if d and (now - d).days <= 5:
                analysts.append(dict(a, t=t, nome=(judg.get(t) or {}).get("nome") or t, data=d.isoformat(),
                                     giudizio=(judg.get(t) or {}).get("giudizio")))
    analysts.sort(key=lambda a: a["data"], reverse=True)

    # ---- notizie per evento
    by_event = {}
    for n in sorted(tagged, key=lambda n: n["ore"]):
        if n["ore"] > 48:
            continue
        for e in n["eventi"] or ["Altre notizie di mercato"]:
            lst = by_event.setdefault(e, [])
            if len(lst) < 14:
                lst.append(dict(titolo=n["titolo"], url=n["url"], fonte=n["fonte"], data=n["data"], citati=n["citati"], temi=n["temi"]))

    # ---- classifiche dei temi
    att = sorted([r for r in themes_out if r.get("attenzione") is not None], key=lambda r: -r["attenzione"])
    per = sorted(themes_out, key=lambda r: -r["periodo"])
    out = dict(ora=now.isoformat(), apertura=opening, temi=att, temi_attenzione=[r["id"] for r in att[:8]],
               temi_favoriti=[r["id"] for r in per if r["periodo"] > 0.15][:6],
               temi_sfavoriti=[r["id"] for r in reversed(per) if r["periodo"] < -0.15][:6],
               movimenti=movers, trimestrali_prossime=upcoming[:40], trimestrali_recenti=recent[:30],
               dividendi=divs[:40], notizie_dividendi=[dict(titolo=n["titolo"], url=n["url"], fonte=n["fonte"], data=n["data"]) for n in div_news],
               analisti=analysts[:40], notizie_eventi=by_event, notizie_24h=len(recent24),
               mese=month, mese_prossimo=next_month, storico_giorni=len({h["data"] for h in hist}) + (0 if any(h["data"] == today for h in hist) else 1),
               stagionalita_gap=seas.get("gap", {}))
    out["in_breve"] = brief(out, themes_out)
    return out


def _aligned(bench, days):
    """Chiusure del benchmark sulle date indicate (ultimo valore noto, poi il primo per le date iniziali)."""
    if not bench:
        return []
    m = dict(zip(bench["d"], bench["c"]))
    last, out = None, []
    for d in days:
        last = m.get(d, last)
        out.append(last)
    first = next((x for x in out if x is not None), None)
    return [x if x is not None else first for x in out] if first is not None else []


MONTHS = ["", "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre"]


def _p(x, d=1):
    return f"{x * 100:+.{d}f}%".replace(".", ",") if x is not None else "n.d."


def brief(out, themes):
    """Frasi riassuntive generate dai dati (nessun testo libero inventato)."""
    lines = []
    fut = [o for o in out["apertura"] if o["gruppo"] == "Future USA"]
    asia = [o for o in out["apertura"] if o["gruppo"] == "Asia"]
    if fut:
        lines.append("Future USA: " + ", ".join(f"{o['nome'].replace('Future ', '')} {_p(o['var'])}" for o in fut[:2])
                     + ("; Asia: " + ", ".join(f"{o['nome']} {_p(o['var'])}" for o in asia[:3]) if asia else "") + ".")
    other = {o["t"]: o for o in out["apertura"]}
    bits = [f"{other[t]['nome']} {_p(other[t]['var'])}" for t in ("EURUSD=X", "CL=F", "GC=F", "BTC-USD") if t in other]
    if bits:
        lines.append("Valute e materie prime: " + ", ".join(bits) + ".")
    byid = {t["id"]: t for t in themes}
    if out["temi_attenzione"]:
        top = [byid[i] for i in out["temi_attenzione"][:3]]
        lines.append("Temi più seguiti: " + "; ".join(f"{t['nome']} ({t['notizie24']} notizie in 24 ore, {t['etf']} {_p(t.get('r1'))})" for t in top) + ".")
    if out["temi_favoriti"]:
        lines.append(f"Favoriti da stagionalità e fattori macro: " + ", ".join(byid[i]["nome"] for i in out["temi_favoriti"][:3]) + ".")
    if out["temi_sfavoriti"]:
        lines.append(f"Sfavoriti: " + ", ".join(byid[i]["nome"] for i in out["temi_sfavoriti"][:3]) + ".")
    mv = out["movimenti"]
    if mv["rialzi"] and mv["ribassi"]:
        lines.append(f"Ultima seduta: in testa {mv['rialzi'][0]['nome']} {_p(mv['rialzi'][0]['var'])}, in coda {mv['ribassi'][0]['nome']} {_p(mv['ribassi'][0]['var'])}.")
    today_e = [e for e in out["trimestrali_prossime"] if e["giorni"] <= 1.2]
    if today_e:
        lines.append("Trimestrali entro domani: " + ", ".join(e["nome"] for e in today_e[:6]) + ".")
    divs = [d for d in out["dividendi"] if 0 <= d["giorni"] <= 7]
    if divs:
        lines.append("Stacchi dividendo nei prossimi 7 giorni: " + ", ".join(f"{d['nome']} ({d['stacco'][8:10]}/{d['stacco'][5:7]})" for d in divs[:6]) + ".")
    if out["analisti"]:
        a = out["analisti"][0]
        az = {"up": "promozione a", "down": "bocciatura a", "main": "conferma", "init": "avvio copertura con", "reit": "ribadisce"}.get(a.get("azione"), "")
        tgt = ""
        if a.get("target") and a.get("target_prec") and a["target"] != a["target_prec"]:
            tgt = f", prezzo obiettivo {a['target_prec']:g} → {a['target']:g}"
        lines.append(f"Ultimo giudizio degli analisti: {a['societa']} su {a['nome']} ({az} {a.get('a') or ''}{tgt}).".replace("( ", "("))
    return lines
