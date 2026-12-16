"""Prezzi medi di carico dall'esportazione delle operazioni di Trade Republic (CSV).

Legge state/estratti/*.csv (Esportazione_operazioni), ricostruisce per ogni ISIN la quantità e il costo
medio ponderato in euro (commissioni incluse, come per il fisco italiano), e scrive config/carico.json con
soli dati aggregati per ISIN: prezzo medio, data del primo acquisto della posizione aperta, dividendi incassati,
risultati realizzati e la composizione del portafoglio (quantità e costo per ISIN) dopo ogni giorno con operazioni,
che serve al grafico dell'andamento.
Il prezzo medio si usa solo se la quantità ricostruita coincide con quella dell'ultimo estratto PDF
(config/portafoglio.json): così un movimento mancante non produce un prezzo sbagliato.
Il CSV contiene dati personali (bonifici, carta, IBAN): dopo l'importazione viene cancellato.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ADD_FREE = {"SPLIT", "BONUS_ISSUE", "INTERMEDIATE_SECURITIES_DISTRIBUTION", "UNBUNDLING", "UNBUNDLING_CANCELLED", "WORTHLESS"}


def num(x):
    try:
        return float(x) if x not in (None, "") else 0.0
    except ValueError:
        return 0.0


def rebuild(rows):
    """rows: dizionari del CSV. Restituisce {ISIN: dict(quantita, costo, dal, dividendi, nome)}.
    In pos["_realizzato"] mette {anno: {ISIN: dict(risultato, imposte)}} delle vendite (costo medio ponderato)."""
    pos, realized, hist = {}, {}, {}
    rows = sorted(rows, key=lambda r: (r.get("datetime") or r.get("date") or ""))
    for r in rows:
        isin, cat, typ = r.get("symbol") or "", r.get("category"), r.get("type")
        if not isin:
            continue
        p = pos.setdefault(isin, dict(quantita=0.0, costo=0.0, dal=None, dividendi=0.0, nome=r.get("name") or ""))
        q = num(r.get("shares"))
        if cat == "TRADING" and typ == "BUY":
            if p["quantita"] <= 1e-9:
                p.update(quantita=0.0, costo=0.0, dal=r.get("date"))
            p["quantita"] += q
            p["costo"] += -num(r.get("amount")) - num(r.get("fee"))
        elif cat == "TRADING" and typ == "SELL" or (cat == "DELIVERY" and q < 0):
            sold = min(abs(q), p["quantita"])
            if cat == "TRADING" and p["quantita"] > 1e-9 and sold > 0:  # plus/minusvalenza realizzata (costo medio)
                anno = (r.get("date") or "")[:4]
                g = num(r.get("amount")) + num(r.get("fee")) - p["costo"] * sold / p["quantita"]
                rz = realized.setdefault(anno, {}).setdefault(isin, dict(risultato=0.0, imposte=0.0))
                rz["risultato"] += g
                rz["imposte"] += -num(r.get("tax"))
            if p["quantita"] > 1e-9:
                p["costo"] *= 1 - sold / p["quantita"]
            p["quantita"] -= sold
        elif cat == "DELIVERY" and q > 0:  # titoli trasferiti in entrata: costo al prezzo indicato
            if p["quantita"] <= 1e-9:
                p.update(quantita=0.0, costo=0.0, dal=r.get("date"))
            p["quantita"] += q
            p["costo"] += q * num(r.get("price"))
        elif cat == "CORPORATE_ACTION" and typ in ADD_FREE:
            p["quantita"] = max(0.0, p["quantita"] + q)  # quote gratuite o annullate: il costo totale non cambia
        elif cat == "CASH" and typ == "STOCKPERK":
            pass  # azione regalata: arriva senza operazione di acquisto, costo zero
        elif cat == "CASH" and typ == "DIVIDEND":
            p["dividendi"] += num(r.get("amount")) + num(r.get("tax"))
        if p["quantita"] <= 1e-9:
            p.update(quantita=0.0, costo=0.0)
        if cat in ("TRADING", "DELIVERY", "CORPORATE_ACTION") and r.get("date"):  # composizione a fine giornata
            hist[r["date"]] = {i: [round(v["quantita"], 6), round(v["costo"], 2)] for i, v in pos.items() if v["quantita"] > 1e-9}
    pos["_storia"] = [[d, hist[d]] for d in sorted(hist)]
    pos["_realizzato"] = {a: {i: {k: round(v, 2) for k, v in d.items()} for i, d in per.items()} for a, per in realized.items()}
    return pos


def apply(pos, portfolio, tol=0.002):
    """Confronta con l'estratto: prezzo medio solo dove le quantità coincidono."""
    out, mism = {}, []
    for h in portfolio.get("posizioni", []):
        isin = h.get("isin")
        p = pos.get(isin or "")
        if not p:
            mism.append(dict(isin=isin, ticker=h.get("ticker"), nota="nessun movimento nel CSV"))
            continue
        q, qp = p["quantita"], float(h.get("quantita") or 0)
        ok = qp > 0 and abs(q - qp) <= max(tol * qp, 1e-4)
        rec = dict(quantita_csv=round(q, 6), quantita_estratto=qp, dal=p["dal"], dividendi_eur=round(p["dividendi"], 2))
        if ok and q > 0:
            rec["prezzo_medio_eur"] = round(p["costo"] / q, 4)
        else:
            mism.append(dict(isin=isin, ticker=h.get("ticker"), nota=f"quantità dal CSV {q:.4f} contro {qp:.4f} dell'estratto: prezzo medio non usato"))
        out[isin] = rec
    return out, mism


def run(state: Path, keep=False) -> dict:
    folder = state / "estratti"
    files = sorted(list(folder.glob("*.csv")) + list(folder.glob("*.CSV")), key=lambda p: p.stat().st_mtime) if folder.exists() else []
    if not files:
        return dict(importato=False, motivo="nessuna esportazione di operazioni")
    try:
        text = files[-1].read_bytes().decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(text)))
        need = {"date", "category", "type", "symbol", "shares", "amount", "fee"}
        if not rows or not need <= set(rows[0]):
            raise ValueError("formato non riconosciuto: serve l'esportazione delle operazioni di Trade Republic (CSV)")
        cfg = state / "config" / "portafoglio.json"
        portfolio = json.loads(cfg.read_text(encoding="utf-8")) if cfg.exists() else {"posizioni": []}
        pos = rebuild(rows)
        realizzato = pos.pop("_realizzato", {})
        storia = pos.pop("_storia", [])
        data, mism = apply(pos, portfolio)
        last = max((r.get("date") or "") for r in rows)
        out = dict(generato=datetime.now(timezone.utc).isoformat(timespec="seconds"), movimenti_fino_al=last,
                   posizioni=data, non_coincidenti=mism, realizzato=realizzato, storia=storia)
        (state / "config").mkdir(parents=True, exist_ok=True)
        (state / "config" / "carico.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return dict(importato=True, movimenti=len(rows), fino_al=last,
                    prezzi=sum(1 for v in data.values() if "prezzo_medio_eur" in v), non_coincidenti=len(mism))
    finally:
        if not keep:
            for f in files:  # dati personali: si cancellano sempre
                f.unlink()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", required=True, type=Path)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    try:
        res, code = run(a.state, a.keep), 0
    except Exception as exc:
        res, code = dict(importato=False, errore=str(exc)[:300]), 2
    if res.get("motivo") is None:
        log = a.state / "storico" / "importazione_movimenti.json"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps(dict(res, quando=datetime.now(timezone.utc).isoformat(timespec="seconds")), ensure_ascii=False), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False))
    sys.exit(code)


if __name__ == "__main__":
    main()
