"""Importa l'estratto «Patrimonio netto» di Trade Republic (PDF) nel file privato del portafoglio.

Uso: caricare il PDF in <stato>/estratti/ (anche dal sito di GitHub: Add file > Upload files), poi avviare il ciclo.
Il ciclo esegue `python3 fa_import.py --state state` prima dei motori:
- legge quantità, ISIN e liquidità dall'estratto più recente non ancora importato;
- abbina ogni ISIN a un ticker: posizione già nota, universo di FinAgent, altrimenti ricerca su Yahoo
  preferendo le quotazioni in euro di Milano e Xetra (gli abbinamenti nuovi sono segnalati da verificare);
- conserva prezzo medio di carico, data di acquisto e metadati delle posizioni già presenti;
- registra le variazioni rispetto al portafoglio precedente (operazioni fatte a mano);
- se i conti non tornano (numero di posizioni o totale) non sovrascrive nulla;
- dopo l'importazione cancella il PDF, che contiene anche dati anagrafici: resta solo ciò che serve.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NUM = r"\d{1,3}(?:\.\d{3})*(?:,\d+)?"
PREFERRED = (".MI", ".DE", ".F", ".PA", ".AS", "")


def num(s: str) -> float:
    return float(s.replace(".", "").replace(",", "."))


def pdf_text(path: Path) -> str:
    from pypdf import PdfReader
    return "\n".join(p.extract_text() or "" for p in PdfReader(str(path)).pages)


def parse(text: str) -> dict:
    """Posizioni, liquidità e data dall'estratto. Solleva ValueError se i conti non tornano."""
    m = re.search(r"al giorno (\d{2})\.(\d{2})\.(\d{4})", text)
    day = f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None
    pos = []
    pat = re.compile(rf"({NUM}) pezzi (.+?)\n(.*?)ISIN: ([A-Z]{{2}}[A-Z0-9]{{9}}\d)(.*?)\n({NUM})\n\d{{2}}\.\d{{2}}\.\d{{4}}\n({NUM})",
                     re.S)
    for g in pat.finditer(text):
        pos.append(dict(isin=g.group(4), nome_estratto=g.group(2).strip(), quantita=num(g.group(1)),
                        prezzo_estratto=num(g.group(6)), valore_estratto=num(g.group(7)),
                        descrizione=" ".join(g.group(3).split())))
    n = re.search(r"NUMERO DI POSIZIONI:\s*(\d+)\s+(" + NUM + ")", text)
    if n and int(n.group(1)) != len(pos):
        raise ValueError(f"lette {len(pos)} posizioni su {n.group(1)}: formato dell'estratto non riconosciuto")
    if n and abs(sum(p["valore_estratto"] for p in pos) - num(n.group(2))) > 1:
        raise ValueError("la somma delle posizioni non coincide con il totale del conto titoli")
    cash = 0.0
    sec = text.split("LIQUIDITÀ", 1)[1] if "LIQUIDITÀ" in text else ""
    for g in re.finditer(rf"^(?!PRODOTTO).+? ({NUM}) EUR\s*$", sec, re.M):
        cash += num(g.group(1))
    s = re.search(rf"Liquidità ({NUM})", text)
    if s and abs(num(s.group(1)) - cash) > 0.01:
        cash = num(s.group(1))
    if not pos:
        raise ValueError("nessuna posizione trovata nell'estratto")
    return dict(data=day, posizioni=pos, liquidita=round(cash, 2))


def guess_meta(p: dict) -> dict:
    """Metadati provvisori per uno strumento nuovo: da verificare e correggere nel file se serve."""
    n = (p["nome_estratto"] + " " + p["descrizione"]).lower()
    fund = p["isin"][:2] in ("IE", "LU") or "(acc)" in n or "(dist)" in n or "etf" in n
    if any(k in n for k in ("gold", "silver", "physical", "commodit")):
        cl, gr = "Materie prime", "Materie prime"
    elif fund and any(k in n for k in ("bond", "gov", "treasury", "aggregate", "corp")):
        cl, gr = "ETF obbligazionario", "Obbligazioni governative" if "gov" in n or "treasury" in n else "Obbligazioni societarie ed emergenti"
    elif fund:
        cl, gr = "ETF azionario", "Temi UCITS"
    else:
        cl = "Azione"
        gr = {"IT": "Azioni Italia", "US": "Azioni USA"}.get(p["isin"][:2], "Azioni Europa")
    area = {"IT": "Italia", "US": "USA"}.get(p["isin"][:2], "Europa") if cl == "Azione" else "Mondo"
    bench = {"Azioni Italia": "FTSEMIB.MI", "Azioni USA": "SPY", "Azioni Europa": "MEUD.PA"}.get(gr, "ACWI")
    if cl == "ETF obbligazionario":
        bench = "AGGH.MI"
    if cl == "Materie prime":
        bench = "DBC"
    return dict(nome=p["nome_estratto"], classe=cl, gruppo=gr, area=area, settore="", bench=bench)


GENERIC = {"ucits", "shares", "ishares", "holdings", "group", "class", "registered", "azioni", "ordinarie", "fund", "funds",
           "public", "limited", "company", "operations", "trust", "index", "global", "world"}


def _tokens(name: str) -> set:
    return {w for w in re.findall(r"[a-z]{4,}", (name or "").lower())} - GENERIC


def resolve(isin: str, name: str = "", client=None) -> str | None:
    """Ticker Yahoo per un ISIN. I simboli restituiti dalla ricerca per ISIN sono certi; quelli costruiti
    cambiando borsa (es. .MI, .DE) si accettano solo se il nome coincide. Preferenza: euro, poi borse con storico."""
    import fa_research as R
    import urllib.parse
    client = client or R.Client()
    url = f"https://query2.finance.yahoo.com/v1/finance/search?q={urllib.parse.quote(isin)}&quotesCount=10&newsCount=0"
    try:
        found = [q["symbol"] for q in json.loads(client.get(url)).get("quotes", []) if q.get("symbol")]
    except Exception:  # noqa: BLE001 - la ricerca è un aiuto, non un requisito
        found = []
    sure = set(found) | {f"{isin}.SG"}
    bases = list(dict.fromkeys(s.split(".")[0] for s in found if not s.startswith(isin)))
    cands = list(dict.fromkeys(found + [b + suf for b in bases for suf in PREFERRED if suf] + [f"{isin}.SG"]))
    try:
        qs = R.quotes(client, cands)
    except Exception:  # noqa: BLE001
        qs = {}
    want = _tokens(name)
    ok = []
    for t in cands:
        q = qs.get(t) or {}
        if not q.get("regularMarketPrice"):
            continue
        if t not in sure and want and not (want & _tokens(q.get("longName") or q.get("shortName"))):
            continue  # stesso codice su un'altra borsa ma società diversa
        suf = "." + t.split(".")[1] if "." in t else ""
        rank = (q.get("currency") != "EUR", PREFERRED.index(suf) if suf in PREFERRED else len(PREFERRED), t.endswith(".SG"))
        ok.append((rank, t))
    for _, t in sorted(ok):
        try:
            R.chart(client, t, "1y")  # serve almeno qualche mese di storico per l'analisi
            return t
        except Exception:  # noqa: BLE001
            continue
    return sorted(ok)[0][1] if ok else (found[0] if found else None)


def merge(parsed: dict, previous: dict, universe: list, resolver=resolve, fonte: str | None = None) -> dict:
    by_isin_prev = {p.get("isin"): p for p in previous.get("posizioni", []) if p.get("isin")}
    by_isin_uni = {}
    for s in universe:
        if s.get("isin") and (s.get("ue", True) or s["isin"] not in by_isin_uni):
            by_isin_uni[s["isin"]] = s["t"]
    out, check, changes = [], [], []
    for p in parsed["posizioni"]:
        old = by_isin_prev.get(p["isin"])
        if old:
            row = dict(old)
        elif p["isin"] in by_isin_uni:
            row = dict(ticker=by_isin_uni[p["isin"]], isin=p["isin"])
        else:
            t = resolver(p["isin"], p["nome_estratto"])
            row = dict(ticker=t or p["isin"], isin=p["isin"], **guess_meta(p))
            check.append(dict(isin=p["isin"], nome=p["nome_estratto"], ticker=t,
                              nota="abbinamento automatico: verificare ticker e classificazione" if t else
                              "ticker non trovato: indicarlo a mano nel file"))
        row["quantita"] = p["quantita"]
        row["prezzo_estratto"] = p["prezzo_estratto"]
        out.append(row)
        before = (old or {}).get("quantita", 0.0)
        if abs(p["quantita"] - before) > 1e-6:
            changes.append(dict(isin=p["isin"], t=row["ticker"], nome=row.get("nome") or p["nome_estratto"], prima=before,
                                dopo=p["quantita"], tipo="nuova" if not old else "aumentata" if p["quantita"] > before else "ridotta"))
    now = {p["isin"] for p in parsed["posizioni"]}
    for isin, old in by_isin_prev.items():
        if isin not in now:
            changes.append(dict(isin=isin, t=old["ticker"], nome=old.get("nome") or old["ticker"], prima=old.get("quantita"),
                                dopo=0.0, tipo="chiusa"))
    cash_before = previous.get("liquidita_eur")
    res = {k: v for k, v in previous.items() if k not in ("posizioni", "liquidita_eur", "variazioni", "da_verificare")}
    res.update(aggiornato=parsed["data"], fonte=fonte or f"estratto del patrimonio netto Trade Republic del {parsed['data']}",
               liquidita_eur=parsed["liquidita"], posizioni=out, variazioni=dict(dal=previous.get("aggiornato"), al=parsed["data"],
               movimenti=changes, liquidita_prima=cash_before, liquidita_dopo=parsed["liquidita"]),
               da_verificare=check)
    return res


def run(state: Path, keep=False) -> dict:
    folder = state / "estratti"
    pdfs = sorted(folder.glob("*.pdf"), key=lambda p: p.stat().st_mtime) if folder.exists() else []
    if not pdfs:
        return dict(importato=False, motivo="nessun estratto da importare")
    cfg = state / "config" / "portafoglio.json"
    previous = json.loads(cfg.read_text(encoding="utf-8")) if cfg.exists() else {"posizioni": [], "liquidita_eur": 0}
    universe = json.loads((ROOT / "fa_universe.json").read_text(encoding="utf-8"))["strumenti"]
    pdf = pdfs[-1]
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    if (previous.get("estratto") or {}).get("sha256") == digest:
        result = dict(importato=False, motivo="estratto già importato")
    else:
        parsed = parse(pdf_text(pdf))
        if previous.get("aggiornato") and parsed["data"] and parsed["data"] < previous["aggiornato"]:
            raise ValueError(f"l'estratto del {parsed['data']} è più vecchio del portafoglio attuale ({previous['aggiornato']})")
        new = merge(parsed, previous, universe)
        new["estratto"] = dict(sha256=digest, importato_il=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(new, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        result = dict(importato=True, data=parsed["data"], posizioni=len(new["posizioni"]), liquidita=new["liquidita_eur"],
                      variazioni=len(new["variazioni"]["movimenti"]), da_verificare=len(new["da_verificare"]))
    if not keep:
        for p in pdfs:  # anche gli estratti più vecchi: contengono dati anagrafici
            p.unlink()
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", required=True, type=Path)
    ap.add_argument("--keep", action="store_true", help="non cancellare i PDF dopo l'importazione")
    a = ap.parse_args()
    log = a.state / "storico" / "importazione.json"
    when = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        res = run(a.state, a.keep)
        code = 0
    except Exception as exc:  # estratto illeggibile o più vecchio: si registra l'errore e si cancella il PDF
        res, code = dict(importato=False, errore=str(exc)[:300]), 2
        if not a.keep:
            for p in (a.state / "estratti").glob("*.[pP][dD][fF]"):
                p.unlink()
    if res.get("motivo") != "nessun estratto da importare":
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps(dict(res, quando=when), ensure_ascii=False), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False))
    sys.exit(code)


if __name__ == "__main__":
    main()
