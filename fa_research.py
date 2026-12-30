"""Motore di ricerca: acquisisce prezzi, multipli, consensus, macro e notizie da fonti pubbliche gratuite.

Ogni fonte che non risponde diventa un gap esplicito nel rapporto, mai un dato inventato.
Solo libreria standard.
"""
from __future__ import annotations

import csv
import http.cookiejar
import io
import json
import math
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# Serie macro FRED: (descrizione, unità)
FRED = {
    "DGS10": ("Rendimento Treasury USA 10 anni", "%"),
    "DGS2": ("Rendimento Treasury USA 2 anni", "%"),
    "T10Y2Y": ("Pendenza curva USA 10a-2a", "pp"),
    "BAMLH0A0HYM2": ("Spread high yield USA", "pp"),
    "VIXCLS": ("VIX volatilità implicita S&P 500", "punti"),
    "IRLTLT01ITM156N": ("Rendimento BTP 10 anni (mensile)", "%"),
    "IRLTLT01DEM156N": ("Rendimento Bund 10 anni (mensile)", "%"),
    "DFF": ("Tasso Fed effettivo", "%"),
    "ECBDFR": ("Tasso BCE sui depositi", "%"),
}

FEEDS = {
    "BBC Business": "https://feeds.bbci.co.uk/news/business/rss.xml",
    "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "Federal Reserve": "https://www.federalreserve.gov/feeds/press_all.xml",
    "BCE": "https://www.ecb.europa.eu/rss/press.html",
    "Il Sole 24 Ore Finanza": "https://www.ilsole24ore.com/rss/finanza.xml",
    "Il Sole 24 Ore Economia": "https://www.ilsole24ore.com/rss/economia.xml",
    "ANSA Economia": "https://www.ansa.it/sito/notizie/economia/economia_rss.xml",
    "CNBC Economia": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258",
    "CNBC Prima pagina": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
    "CNBC Trimestrali": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839135",
    "CNBC Finanza": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664",
    "WSJ Mercati": "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain",
    "Financial Times Mercati": "https://www.ft.com/markets?format=rss",
    "Bloomberg Mercati": "https://feeds.bloomberg.com/markets/news.rss",
    "Seeking Alpha": "https://seekingalpha.com/market_currents.xml",
    "Investing.com": "https://www.investing.com/rss/news.rss",
}

QUOTE_FIELDS = [
    "quoteType", "currency", "longName", "shortName", "regularMarketPrice", "regularMarketChangePercent",
    "regularMarketTime", "fiftyTwoWeekHigh", "fiftyTwoWeekLow", "marketCap", "trailingPE", "forwardPE",
    "priceToBook", "trailingAnnualDividendYield", "dividendYield", "epsTrailingTwelveMonths", "epsForward",
    "averageAnalystRating", "netExpenseRatio", "netAssets", "ytdReturn", "averageDailyVolume3Month",
    "earningsTimestamp", "earningsTimestampStart", "exchange", "fullExchangeName", "beta",
    "regularMarketVolume", "averageDailyVolume10Day", "isEarningsDateEstimate", "dividendRate", "dividendDate",
    "exDividendDate", "trailingAnnualDividendRate", "marketState", "regularMarketChange",
]
SUMMARY_FIELDS = {
    "financialData": ["targetMeanPrice", "targetLowPrice", "targetHighPrice", "recommendationMean",
                      "recommendationKey", "numberOfAnalystOpinions", "revenueGrowth", "earningsGrowth",
                      "grossMargins", "operatingMargins", "profitMargins", "returnOnEquity", "returnOnAssets",
                      "debtToEquity", "currentRatio", "freeCashflow", "totalRevenue", "totalDebt", "totalCash"],
    "defaultKeyStatistics": ["pegRatio", "enterpriseToEbitda", "beta", "heldPercentInstitutions",
                             "shortPercentOfFloat", "payoutRatio"],
    "summaryProfile": ["sector", "industry", "country", "fullTimeEmployees", "longBusinessSummary"],
    "summaryDetail": ["payoutRatio", "fiveYearAvgDividendYield", "exDividendDate"],
}


class Client:
    """HTTP con cookie e crumb Yahoo; ritenta con attesa crescente."""

    def __init__(self, timeout=20, ua=UA):
        self.timeout = timeout
        self.ua = ua
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self._crumb = None

    def get(self, url, tries=3, limit=25_000_000):
        last = None
        for attempt in range(tries):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.ua, "Accept": "*/*"})
                with self.opener.open(req, timeout=self.timeout) as resp:
                    return resp.read(limit)
            except urllib.error.HTTPError as exc:
                last = exc
                if exc.code in (400, 401, 403, 404):
                    raise
            except OSError as exc:
                last = exc
            time.sleep(1.5 * (attempt + 1))
        raise last

    def crumb(self):
        if self._crumb is None:
            try:
                self.get("https://fc.yahoo.com", tries=1)
            except Exception:
                pass  # risponde 404 ma imposta il cookie
            self._crumb = self.get("https://query1.finance.yahoo.com/v1/test/getcrumb").decode().strip()
            if not self._crumb or "<" in self._crumb:
                raise ValueError("crumb Yahoo non valido")
        return self._crumb


def _finite(x):
    return isinstance(x, (int, float)) and math.isfinite(x)


def chart(client, ticker, rng="5y"):
    """Serie giornaliera: date, chiusure rettificate, chiusure, volumi. Esclude la seduta in corso."""
    last = None
    sym = urllib.parse.quote(ticker)
    for host in ("query2", "query1"):
        if rng.startswith("dal:"):  # storico lungo giornaliero: con range=max Yahoo restituisce dati mensili
            p1 = int(datetime.fromisoformat(rng[4:]).replace(tzinfo=timezone.utc).timestamp())
            span = f"period1={p1}&period2={int(datetime.now(timezone.utc).timestamp())}"
        else:
            span = f"range={rng}"
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?{span}&interval=1d&events=div,splits"
        try:
            res = json.loads(client.get(url))["chart"]["result"][0]
            meta = res["meta"]
            ts = res.get("timestamp") or []
            q = res["indicators"]["quote"][0]
            adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or q["close"]
            out = {"d": [], "c": [], "p": [], "v": []}
            gmt = meta.get("gmtoffset", 0)
            for i, t in enumerate(ts):
                a, c = adj[i], q["close"][i]
                if not (_finite(a) and _finite(c) and a > 0 and c > 0):
                    continue
                day = datetime.fromtimestamp(t + gmt, timezone.utc).date().isoformat()
                if out["d"] and out["d"][-1] == day:
                    out["c"][-1], out["p"][-1] = a, c
                    continue
                out["d"].append(day)
                out["c"].append(round(a, 6))
                out["p"].append(round(c, 6))
                v = q.get("volume", [None] * len(ts))[i]
                out["v"].append(int(v) if _finite(v) else 0)
            if len(out["d"]) < 20:  # i titoli quotati da poco (IPO) hanno un'analisi parziale da 20 sedute
                raise ValueError("storico insufficiente")
            # Se il mercato è aperto l'ultima barra è provvisoria: la scartiamo.
            per = meta.get("currentTradingPeriod", {}).get("regular", {})
            now = time.time()
            if per and per.get("start", 0) <= now < per.get("end", 0) and out["d"][-1] == datetime.fromtimestamp(now + gmt, timezone.utc).date().isoformat():
                for k in out:
                    out[k].pop()
                out["provvisoria_scartata"] = True
            out["valuta"] = meta.get("currency")
            out["fonte"] = url
            return out
        except (ValueError, KeyError, IndexError, TypeError, OSError) as exc:
            last = exc
    raise ValueError(f"{type(last).__name__}: {last}")


def intraday(client, ticker):
    """Prezzi a 30 minuti delle ultime 5 sedute, per giorno: {"2026-12-15": [prezzi]}. Servono solo al grafico 1g."""
    last = None
    for host in ("query2", "query1"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker)}?range=5d&interval=30m"
        try:
            res = json.loads(client.get(url))["chart"]["result"][0]
            gmt = res["meta"].get("gmtoffset", 0)
            out = {}
            for t, c in zip(res.get("timestamp") or [], res["indicators"]["quote"][0]["close"]):
                if _finite(c) and c > 0:
                    out.setdefault(datetime.fromtimestamp(t + gmt, timezone.utc).date().isoformat(), []).append(round(c, 4))
            if not out:
                raise ValueError("nessun prezzo infragiornaliero")
            return out
        except (ValueError, KeyError, IndexError, TypeError, OSError) as exc:
            last = exc
    raise ValueError(f"{type(last).__name__}: {last}")


def quotes(client, tickers):
    out = {}
    crumb = client.crumb()
    for i in range(0, len(tickers), 40):
        part = ",".join(urllib.parse.quote(t) for t in tickers[i:i + 40])
        url = f"https://query1.finance.yahoo.com/v7/finance/quote?symbols={part}&crumb={urllib.parse.quote(crumb)}"
        for r in json.loads(client.get(url))["quoteResponse"]["result"]:
            out[r["symbol"]] = {k: r.get(k) for k in QUOTE_FIELDS if r.get(k) is not None}
    return out


EVENT_MODULES = ["calendarEvents", "earningsHistory", "upgradeDowngradeHistory"]


def _raw(v):
    return v.get("raw") if isinstance(v, dict) else v


def summary(client, ticker):
    crumb = client.crumb()
    mods = ",".join(list(SUMMARY_FIELDS) + EVENT_MODULES)
    url = (f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(ticker)}"
           f"?modules={mods}&crumb={urllib.parse.quote(crumb)}")
    res = json.loads(client.get(url))["quoteSummary"]["result"][0]
    out = {}
    for mod, fields in SUMMARY_FIELDS.items():
        block = res.get(mod) or {}
        for f in fields:
            v = block.get(f)
            if isinstance(v, dict):
                v = v.get("raw")
            if v is not None and v != {}:
                out[f] = v
    cal = res.get("calendarEvents") or {}
    earn = cal.get("earnings") or {}
    ev = dict(trimestrale=[_raw(x) for x in earn.get("earningsDate") or []],
              trimestrale_stimata=earn.get("isEarningsDateEstimate"),
              eps_atteso=_raw(earn.get("earningsAverage")), ricavi_attesi=_raw(earn.get("revenueAverage")),
              stacco=_raw(cal.get("exDividendDate")), pagamento=_raw(cal.get("dividendDate")))
    ev["storico_utili"] = [dict(trimestre=_raw(h.get("quarter")), eps=_raw(h.get("epsActual")), atteso=_raw(h.get("epsEstimate")),
                                sorpresa=_raw(h.get("surprisePercent")))
                           for h in ((res.get("earningsHistory") or {}).get("history") or [])][-4:]
    ev["analisti"] = [dict(data=h.get("epochGradeDate"), societa=h.get("firm"), a=h.get("toGrade"), da=h.get("fromGrade"),
                           azione=h.get("action"), target=h.get("currentPriceTarget"), target_prec=h.get("priorPriceTarget"),
                           azione_target=h.get("priceTargetAction"))
                      for h in ((res.get("upgradeDowngradeHistory") or {}).get("history") or [])[:12]]
    out["eventi"] = ev
    if "longBusinessSummary" in out:
        out["longBusinessSummary"] = out["longBusinessSummary"][:700]
    return out


def fred(client, sid, days=900):
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + sid
    rows = csv.reader(io.StringIO(client.get(url).decode("utf-8-sig")))
    next(rows)
    cutoff = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()
    pts = []
    for day, value in rows:
        if value in ("", ".") or day < cutoff:
            continue
        v = float(value)
        if math.isfinite(v):
            pts.append([day, v])
    if not pts:
        raise ValueError("nessuna osservazione")
    return pts


def _parse_date(stamp):
    if not stamp:
        return None
    try:
        d = parsedate_to_datetime(stamp)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def rss(client, url, source, now, days=7, ticker=None):
    root = ET.fromstring(client.get(url, tries=2))
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        d = _parse_date(item.findtext("pubDate") or item.findtext("{http://purl.org/dc/elements/1.1/}date"))
        if not (title and link and d):
            continue
        if now - timedelta(days=days) <= d <= now + timedelta(hours=2):
            n = dict(fonte=source, titolo=re.sub(r"\s+", " ", title), url=link, data=d.isoformat())
            if ticker:
                n["tickers"] = [ticker]
            out.append(n)
    return out


def ticker_news(client, ticker, now):
    url = ("https://feeds.finance.yahoo.com/rss/2.0/headline?s=" + urllib.parse.quote(ticker)
           + "&region=US&lang=en-US")
    return rss(client, url, "Yahoo Finance", now, days=10, ticker=ticker)


def screener(client, scr, count=25):
    url = (f"https://query1.finance.yahoo.com/v1/finance/screener/predefined/saved?scrIds={scr}&count={count}"
           f"&crumb={urllib.parse.quote(client.crumb())}")
    rows = json.loads(client.get(url))["finance"]["result"][0]["quotes"]
    keep = ["symbol", "shortName", "longName", "regularMarketPrice", "regularMarketChangePercent", "regularMarketVolume",
            "averageDailyVolume3Month", "marketCap", "currency", "fullExchangeName"]
    return [{k: r.get(k) for k in keep if r.get(k) is not None} for r in rows]


def monthly_max(client, ticker):
    """Chiusure mensili rettificate su tutto lo storico (per la stagionalità)."""
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker)}?range=max&interval=1mo"
    res = json.loads(client.get(url))["chart"]["result"][0]
    adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or res["indicators"]["quote"][0]["close"]
    out = {}
    for t, v in zip(res.get("timestamp") or [], adj):
        if _finite(v) and v > 0:
            out[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m")] = v
    if len(out) < 36:
        raise ValueError("storico mensile insufficiente")
    return sorted(out.items())


def collect(universe_tickers, extra_tickers, news_tickers, fundamentals_tickers, now=None, workers=6, client=None,
            extra_quotes=None, screeners=("day_gainers", "day_losers", "most_actives"), intraday_tickers=()):
    """Esegue tutte le acquisizioni e restituisce un'istantanea con i gap per fonte."""
    now = now or datetime.now(timezone.utc)
    client = client or Client()
    extra_quotes = list(extra_quotes or [])
    snap = {"generato": now.isoformat(), "serie": {}, "quote": {}, "fondamentali": {}, "macro": {},
            "notizie": [], "gap": {}, "fonti": {}, "intraday": {}}
    all_tickers = list(dict.fromkeys(list(universe_tickers) + list(extra_tickers)))

    def guard(name, fn, *a):
        try:
            return fn(*a)
        except Exception as exc:  # ogni errore resta un gap della singola fonte
            snap["gap"][name] = f"{type(exc).__name__}: {exc}"[:240]
            return None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        charts = {t: pool.submit(guard, "prezzi " + t, chart, client, t) for t in all_tickers}
        feeds = {n: pool.submit(guard, "notizie " + n, rss, client, u, n, now, 4) for n, u in FEEDS.items()}
        days = {t: pool.submit(guard, "infragiornaliero " + t, intraday, client, t) for t in intraday_tickers}
        for t, f in charts.items():
            if f.result():
                snap["serie"][t] = f.result()
        for t, f in days.items():
            if f.result():
                snap["intraday"][t] = f.result()
        for n, f in feeds.items():
            items = f.result() or []
            snap["fonti"]["notizie " + n] = len(items)
            snap["notizie"].extend(items)
    # FRED rifiuta le raffiche parallele: richieste in sequenza con attesa più lunga
    # e chiude la connessione agli user agent da browser: usa un nome di client generico
    slow = Client(timeout=40, ua="FinAgent-research/4.0")
    for sid in FRED:
        pts = guard("FRED " + sid, fred, slow, sid)
        if pts:
            snap["macro"][sid] = pts
    # ripieghi da Yahoo per le serie di mercato essenziali
    for sid, sym in (("VIXCLS", "^VIX"), ("DGS10", "^TNX")):
        if sid not in snap["macro"]:
            s = guard("prezzi " + sym, chart, client, sym, "3y")
            if s:
                snap["macro"][sid] = [[d, round(v, 4)] for d, v in zip(s["d"], s["p"])]
                snap["fonti"]["ripiego " + sid] = "Yahoo " + sym
                snap["gap"].pop("FRED " + sid, None)
    q = guard("quote Yahoo", quotes, client, list(dict.fromkeys(all_tickers + extra_quotes)))
    if q:
        snap["quote"] = q
    snap["screener"] = {}
    for scr in screeners:
        rows = guard("lista Yahoo " + scr, screener, client, scr)
        if rows:
            snap["screener"][scr] = rows
    with ThreadPoolExecutor(max_workers=workers) as pool:
        fund = {t: pool.submit(guard, "fondamentali " + t, summary, client, t) for t in fundamentals_tickers}
        tnews = {t: pool.submit(guard, "notizie " + t, ticker_news, client, t, now) for t in news_tickers}
        for t, f in fund.items():
            if f.result():
                snap["fondamentali"][t] = f.result()
        for t, f in tnews.items():
            snap["notizie"].extend(f.result() or [])
    seen, uniq = set(), []
    for n in sorted(snap["notizie"], key=lambda n: n["data"], reverse=True):
        key = n["url"].split("?")[0]
        if key in seen:
            for u in uniq:
                if u["url"].split("?")[0] == key and n.get("tickers"):
                    u["tickers"] = sorted(set(u.get("tickers", [])) | set(n["tickers"]))
            continue
        seen.add(key)
        uniq.append(n)
    snap["notizie"] = uniq
    snap["fonti"]["prezzi"] = f"{len(snap['serie'])}/{len(all_tickers)}"
    snap["fonti"]["quote"] = f"{len(snap['quote'])}/{len(set(all_tickers + extra_quotes))}"
    snap["fonti"]["fondamentali"] = f"{len(snap['fondamentali'])}/{len(fundamentals_tickers)}"
    snap["fonti"]["macro"] = f"{len(snap['macro'])}/{len(FRED)}"
    return snap
