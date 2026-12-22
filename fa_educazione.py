"""Educazione finanziaria: catalogo degli episodi delle fonti scelte e appunti su cosa insegnano alla strategia.

- Fonti: studi/fonti_educazione.json (podcast con feed RSS pubblico).
- Catalogo: consiglio/educazione/catalogo.json nel repository dello stato, rigenerato dal ciclo una volta a settimana:
  per ogni episodio solo numero, titolo, data, link e temi (parole chiave del titolo e della descrizione).
  Per le fonti con «tutti» si tengono tutti gli episodi, per le altre gli ultimi e quelli sui temi del motore.
- Appunti: consiglio/educazione/appunti.json, scritti e corretti dal consiglio delle AI (vedi consiglio/ISTRUZIONI.md):
  cosa si è imparato, da quale fonte, e se per FinAgent è confermato, smentito, da collaudare o adottato.
- Sbobinatore: consiglio/educazione/sbobinati.json, una voce per episodio analizzato: riassunto con parole nostre, mappa
  concettuale, punti accettati, da collaudare e rifiutati. «base» dice da cosa viene l'analisi: «trascrizione» (testo
  integrale) oppure «descrizione» (solo titolo e note dell'episodio). Il testo integrale non si salva mai.
"""
from __future__ import annotations

import html
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UA = "fin-agent-educazione/1.0"
GIORNI_AGGIORNAMENTO = 7
ULTIMI = 40  # episodi recenti per le fonti senza «tutti»

TEMI = {
    "tasse": r"\btass[ae]\b|tassazion|fiscal|plusvalen|minusvalen|zainett|\bimpost[ae]\b|\bbollo\b|\btax",
    "previdenza": r"pension|tfr|previden|retire|riscatt",
    "asset allocation": r"asset allocation|allocazion|portafogli|portfolio|60/40|diversific",
    "ETF e indici": r"\betf|indic|passiv|index|bogle|vanguard",
    "fattori": r"fattor|factor|value invest|value premium|momentum|quality|small cap|smart beta",
    "ribilanciamento": r"ribilanc|rebalanc",
    "obbligazioni": r"obbligaz|bond|tass[io] d'interesse|interest rate|duration|btp",
    "oro e materie prime": r"\boro\b|gold|materie prime|commodit",
    "comportamento": r"bias|comportament|behavio|emozion|panic|psicolog",
    "rischio e crisi": r"crisi|crash|ribass|drawdown|risk|rischi|bolla|bubble",
    "azioni singole": r"stock picking|azioni singol|singole azion|individual stock",
    "costi": r"\bcost[io]?\b|\bcosts\b|commission|\bfees?\b|\bter\b",
    "valutazioni": r"cape|valutazion|valuation|sopravvalut",
    "trend e timing": r"trend|timing|market timing|media mobile|moving average",
    "valute": r"valut|cambio|currency|dollar",
}
TEMI_MOTORE = {"tasse", "asset allocation", "ETF e indici", "fattori", "ribilanciamento", "obbligazioni",
               "oro e materie prime", "rischio e crisi", "costi", "valutazioni", "trend e timing", "valute"}


def _testo(x):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(x or ""))).strip()


def temi(testo):
    t = (testo or "").lower()
    return [k for k, rx in TEMI.items() if re.search(rx, t)]


def parse_feed(raw: bytes, fonte: dict) -> dict:
    root = ET.fromstring(raw)
    ch = root.find("channel")
    out = []
    for it in ch.findall("item") if ch is not None else []:
        titolo = _testo(it.findtext("title"))
        if not titolo:
            continue
        try:
            d = parsedate_to_datetime(it.findtext("pubDate")).date().isoformat()
        except (TypeError, ValueError):
            d = None
        enc = it.find("enclosure")
        link = (it.findtext("link") or "").strip() or (enc.get("url") if enc is not None else "")
        m = re.match(r"\s*(?:ep\.?\s*|#)?(\d{1,4})[.:)\s-]", titolo, re.I)
        out.append(dict(n=int(m.group(1)) if m else None, titolo=titolo[:200], data=d, link=link,
                        temi=temi(titolo + " " + _testo(it.findtext("description"))[:400])))
    out.sort(key=lambda e: e["data"] or "", reverse=True)
    if not fonte.get("tutti"):
        out = out[:ULTIMI] + [e for e in out[ULTIMI:] if TEMI_MOTORE & set(e["temi"])][:200]
    sito = fonte.get("sito") or (ch.findtext("link") if ch is not None else None)
    return dict({k: v for k, v in fonte.items() if k != "tutti"}, sito=sito, episodi=out, totale=len(out))


def fetch(url, timeout=40):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def update_catalog(state: Path, force=False, now=None) -> dict:
    """Rigenera il catalogo se ha più di una settimana (o con force). Una fonte che non risponde tiene i dati vecchi."""
    now = now or datetime.now(timezone.utc)
    path = state / "consiglio" / "educazione" / "catalogo.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    try:
        age = now - datetime.fromisoformat(old.get("aggiornato"))
    except (TypeError, ValueError):
        age = None
    if not force and age is not None and age < timedelta(days=GIORNI_AGGIORNAMENTO):
        return dict(aggiornato=False, motivo="catalogo recente")
    fonti = json.loads((ROOT / "studi" / "fonti_educazione.json").read_text(encoding="utf-8"))["fonti"]
    prev = {f["id"]: f for f in old.get("fonti", [])}
    out, errori = [], {}
    for f in fonti:
        try:
            out.append(parse_feed(fetch(f["feed"]), f))
        except Exception as exc:  # noqa: BLE001 - una fonte giù non ferma il ciclo
            errori[f["id"]] = f"{type(exc).__name__}: {exc}"[:200]
            if f["id"] in prev:
                out.append(prev[f["id"]])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(aggiornato=now.isoformat(timespec="seconds"), fonti=out, errori=errori),
                               ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    return dict(aggiornato=True, fonti=len(out), episodi=sum(len(f["episodi"]) for f in out), errori=errori)


def controlla_sbobinati(voci, id_appunti=None) -> list:
    """Errori di formato in sbobinati.json (lista vuota = tutto a posto): la pagina non deve mai mostrare voci a metà."""
    err, visti = [], set()
    for k, v in enumerate(voci or []):
        nome = v.get("id") or f"voce {k + 1}"
        if nome in visti:
            err.append(f"{nome}: id ripetuto")
        visti.add(nome)
        for c in ("id", "fonte", "titolo", "data", "link", "argomento", "riassunto"):
            if not v.get(c):
                err.append(f"{nome}: manca «{c}»")
        if v.get("base") not in ("trascrizione", "descrizione"):
            err.append(f"{nome}: «base» deve essere trascrizione o descrizione")
        rami = (v.get("mappa") or {}).get("rami") or []
        if not (v.get("mappa") or {}).get("centro") or not rami or any(not r.get("titolo") for r in rami):
            err.append(f"{nome}: mappa concettuale incompleta")
        for gruppo in ("accettati", "da_collaudare", "rifiutati"):
            for p in v.get(gruppo) or []:
                if not p.get("punto") or not p.get("motivo"):
                    err.append(f"{nome}: in «{gruppo}» servono punto e motivo")
                if id_appunti is not None and p.get("appunto") and p["appunto"] not in id_appunti:
                    err.append(f"{nome}: appunto «{p['appunto']}» inesistente")
    return err


def load(state: Path):
    """Catalogo e appunti per la pagina e il fascicolo."""
    d = state / "consiglio" / "educazione"
    read = lambda n: json.loads((d / n).read_text(encoding="utf-8")) if (d / n).exists() else None
    cat, app, sbo = read("catalogo.json"), read("appunti.json"), read("sbobinati.json")
    if not cat and not app and not sbo:
        return None
    guasti = {e.split(":")[0] for e in controlla_sbobinati((sbo or {}).get("episodi"))}
    buoni = [v for v in (sbo or {}).get("episodi", []) if v.get("id") not in guasti and v.get("id")]
    return dict(catalogo=cat, appunti=(app or {}).get("appunti", []), appunti_aggiornati=(app or {}).get("aggiornato"),
                sbobinati=buoni, sbobinati_aggiornati=(sbo or {}).get("aggiornato"), sbobinati_scartati=len((sbo or {}).get("episodi", [])) - len(buoni))
