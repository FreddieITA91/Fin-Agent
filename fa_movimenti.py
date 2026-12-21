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

# versamenti e prelievi: entrano ed escono dal conto, non sono guadagni o perdite
EXTERNAL = {"CUSTOMER_INBOUND", "CUSTOMER_INPAYMENT", "TRANSFER_INSTANT_INBOUND", "TRANSFER_INBOUND", "MANUAL",
            "CARD_TRANSACTION", "CUSTOMER_OUTBOUND", "TRANSFER_OUTBOUND", "TRANSFER_INSTANT_OUTBOUND", "PAYOUT"}
ADD_FREE = {"SPLIT", "BONUS_ISSUE", "INTERMEDIATE_SECURITIES_DISTRIBUTION", "UNBUNDLING", "UNBUNDLING_CANCELLED", "WORTHLESS"}


def num(x):
    try:
        return float(x) if x not in (None, "") else 0.0
    except ValueError:
        return 0.0


def gross(r):
    """Controvalore in euro senza commissioni. Per i titoli si usa l'importo regolato (la colonna «price»
    dell'esportazione è errata su alcune righe); per le obbligazioni il prezzo secco per il nominale, perché
    l'importo comprende il rateo di interessi, che non fa parte del costo fiscale."""
    if (r.get("asset_class") or "") == "BOND" and num(r.get("price")):
        return abs(num(r.get("shares"))) * num(r.get("price"))
    return abs(num(r.get("amount")))


def rebuild(rows):
    """rows: dizionari del CSV. Restituisce {ISIN: dict(quantita, costo, dal, dividendi, nome)}.
    Chiavi di servizio (tolte da run): _realizzato {anno: {ISIN: dict(risultato, imposte)}}, _vendite (una riga per
    vendita, con classe e descrizione per la natura fiscale), _storia (composizione a fine giornata), _prezzi (prezzi in
    euro delle operazioni, per valutare i titoli senza serie storica), _conto (flussi e costi)."""
    pos, realized, hist, sales, trade_px, splits = {}, {}, {}, [], {}, {}
    cash_day = {}
    cash, ext, flows, costs = 0.0, 0.0, {}, dict(commissioni=0.0, tobin=0.0, imposte_vendite=0.0, imposte_proventi=0.0,
                                                   bollo=0.0, ricalcoli_imposte=0.0, dividendi_netti=0.0, interessi_netti=0.0)
    # per data, poi per orario: le operazioni societarie si registrano giorni dopo la data in cui valgono
    rows = sorted(rows, key=lambda r: (r.get("date") or (r.get("datetime") or "")[:10], r.get("datetime") or ""))
    for r in rows:
        isin, cat, typ, day = r.get("symbol") or "", r.get("category"), r.get("type"), r.get("date") or ""
        amount, fee, tax = num(r.get("amount")), num(r.get("fee")), num(r.get("tax"))
        cash += amount + fee + tax
        costs["commissioni"] += -fee
        if cat == "CASH" and typ in EXTERNAL:
            ext += amount + fee
            flows[day] = flows.get(day, 0.0) + amount + fee
        elif cat == "CASH" and typ == "TAX_OPTIMIZATION":  # bollo sul deposito o ricalcolo delle imposte sulle vendite
            costs["ricalcoli_imposte" if "recalculation" in (r.get("description") or "").lower() else "bollo"] += -tax
        elif cat == "CASH" and typ == "INTEREST_PAYMENT":
            costs["interessi_netti"] += amount + tax
            costs["imposte_proventi"] += -tax
        if day:
            flows.setdefault(day, 0.0)
            cash_day[day] = cash
        if not isin:
            continue
        p = pos.setdefault(isin, dict(quantita=0.0, costo=0.0, dal=None, dividendi=0.0, nome=r.get("name") or ""))
        q = num(r.get("shares"))
        if cat == "TRADING" and typ in ("BUY", "SELL") and q:
            trade_px.setdefault(isin, {})[day] = gross(r) / abs(q)
        if cat == "TRADING" and typ == "BUY":
            if p["quantita"] <= 1e-9:
                p.update(quantita=0.0, costo=0.0, dal=day)
            ftt = -tax if (r.get("asset_class") or "") != "BOND" else 0.0  # Tobin tax: onere accessorio, entra nel costo
            costs["tobin"] += max(0.0, ftt)
            p["quantita"] += q
            p["costo"] += gross(r) - fee + max(0.0, ftt)
        elif cat == "DELIVERY" and typ == "MIGRATION":
            pass  # cambio di deposito interno al broker (15/04/2025): stessi titoli, stesso costo fiscale
        elif cat == "TRADING" and typ == "SELL" or (cat == "DELIVERY" and q < 0):
            sold = min(abs(q), p["quantita"])
            if cat == "TRADING" and p["quantita"] > 1e-9 and sold > 0:  # plus/minusvalenza realizzata (costo medio)
                anno = day[:4]
                g = gross(r) + fee - p["costo"] * sold / p["quantita"]
                costs["imposte_vendite"] += -tax
                rz = realized.setdefault(anno, {}).setdefault(isin, dict(risultato=0.0, imposte=0.0))
                rz["risultato"] += g
                rz["imposte"] += -tax
                sales.append(dict(d=day, isin=isin, classe=r.get("asset_class") or "", nome=r.get("name") or "",
                                  descrizione=(r.get("description") or "")[:120], risultato=round(g, 2), imposte=round(-tax, 2)))
            if p["quantita"] > 1e-9:
                p["costo"] *= 1 - sold / p["quantita"]
            p["quantita"] -= sold
        elif cat == "DELIVERY" and q > 0:  # titoli trasferiti in entrata da un altro intermediario: costo al prezzo indicato
            if p["quantita"] <= 1e-9:
                p.update(quantita=0.0, costo=0.0, dal=day)
            p["quantita"] += q
            p["costo"] += q * num(r.get("price"))
        elif cat == "CORPORATE_ACTION" and typ in ADD_FREE:
            if typ in ("SPLIT", "BONUS_ISSUE") and p["quantita"] > 1e-9 and q > 0:
                # prezzi passati sulla scala finale (come le serie rettificate); il fattore serve a convertire le
                # quantità storiche (fa_andamento)
                f = (p["quantita"] + q) / p["quantita"]
                trade_px[isin] = {d: v / f for d, v in trade_px.get(isin, {}).items()}
                splits.setdefault(isin, []).append([day, round(f, 8)])
            p["quantita"] = max(0.0, p["quantita"] + q)  # quote gratuite o annullate: il costo totale non cambia
        elif cat == "CASH" and typ == "STOCKPERK":
            pass  # azione regalata: arriva senza operazione di acquisto, costo zero
        elif cat == "CASH" and typ == "DIVIDEND":
            p["dividendi"] += amount + tax
            costs["dividendi_netti"] += amount + tax
            costs["imposte_proventi"] += -tax
        if p["quantita"] <= 1e-9:
            p.update(quantita=0.0, costo=0.0)
        if cat in ("TRADING", "DELIVERY", "CORPORATE_ACTION") and day:  # composizione a fine giornata
            hist[day] = {i: [round(v["quantita"], 6), round(v["costo"], 2)] for i, v in pos.items() if v["quantita"] > 1e-9}
    pos["_storia"] = [[d, hist[d]] for d in sorted(hist)]
    pos["_realizzato"] = {a: {i: {k: round(v, 2) for k, v in d.items()} for i, d in per.items()} for a, per in realized.items()}
    pos["_vendite"] = sales
    pos["_prezzi"] = {i: [[d, round(v, 6)] for d, v in sorted(px.items())] for i, px in trade_px.items()}
    pos["_frazionamenti"] = splits
    pos["_conto"] = dict(versamenti_netti=round(ext, 2), liquidita=round(cash, 2),
                         flussi=[[d, round(v, 2)] for d, v in sorted(flows.items()) if abs(v) >= 0.005],
                         giorni=[[d, round(flows.get(d, 0.0), 2), round(cash_day[d], 2)] for d in sorted(cash_day)],
                         costi={k: round(v, 2) for k, v in costs.items()})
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
        extra = {k: pos.pop("_" + k) for k in ("vendite", "prezzi", "frazionamenti", "conto")}
        data, mism = apply(pos, portfolio)
        last = max((r.get("date") or "") for r in rows)
        out = dict(generato=datetime.now(timezone.utc).isoformat(timespec="seconds"), movimenti_fino_al=last,
                   posizioni=data, non_coincidenti=mism, realizzato=realizzato, storia=storia, **extra)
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
