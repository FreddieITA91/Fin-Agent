"""Prezzi medi di carico dall'esportazione delle operazioni di Trade Republic (CSV).

Legge state/estratti/*.csv (Esportazione_operazioni), ricostruisce per ogni ISIN la quantità e il costo
medio ponderato in euro (commissioni incluse, come per il fisco italiano), e scrive config/carico.json con
soli dati aggregati per ISIN: prezzo medio, data del primo acquisto della posizione aperta, dividendi incassati,
risultati realizzati e la composizione del portafoglio (quantità e costo per ISIN) dopo ogni giorno con operazioni,
che serve al grafico dell'andamento.
Dallo stesso CSV si aggiornano anche posizioni e liquidità (config/portafoglio.json), senza bisogno del PDF, ma solo se
il file contiene tutta la storia del conto: vedi `controlla_completezza`.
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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent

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
    per_anno = {}  # costi e ordini per anno (pagina dei costi, fa_costi)
    cash, ext, flows, costs = 0.0, 0.0, {}, dict(commissioni=0.0, tobin=0.0, imposte_vendite=0.0, imposte_proventi=0.0,
                                                   bollo=0.0, ricalcoli_imposte=0.0, dividendi_netti=0.0, interessi_netti=0.0)
    # per data, poi per orario: le operazioni societarie si registrano giorni dopo la data in cui valgono
    rows = sorted(rows, key=lambda r: (r.get("date") or (r.get("datetime") or "")[:10], r.get("datetime") or ""))
    for r in rows:
        isin, cat, typ, day = r.get("symbol") or "", r.get("category"), r.get("type"), r.get("date") or ""
        amount, fee, tax = num(r.get("amount")), num(r.get("fee")), num(r.get("tax"))
        cash += amount + fee + tax
        costs["commissioni"] += -fee
        ya = per_anno.setdefault(day[:4] or "senza data", dict(commissioni=0.0, tobin=0.0, imposte_vendite=0.0, ordini=0, ordini_gratuiti=0))
        ya["commissioni"] += -fee
        if cat == "TRADING" and typ in ("BUY", "SELL"):
            ya["ordini"] += 1
            ya["ordini_gratuiti"] += 1 if abs(fee) < 0.005 else 0  # piani di accumulo e operazioni senza commissione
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
            ya["tobin"] += max(0.0, ftt)
            p["quantita"] += q
            p["costo"] += gross(r) - fee + max(0.0, ftt)
        elif cat == "DELIVERY" and typ == "MIGRATION":
            pass  # cambio di deposito interno al broker (15/04/2025): stessi titoli, stesso costo fiscale
        elif cat == "TRADING" and typ == "SELL" or (cat == "DELIVERY" and q < 0):
            sold = min(abs(q), p["quantita"])
            if cat == "TRADING" and p["quantita"] > 1e-9 and sold > 0:  # plus/minusvalenza realizzata (costo medio)
                anno = day[:4]
                costo_v = p["costo"] * sold / p["quantita"]
                g = gross(r) + fee - costo_v
                costs["imposte_vendite"] += -tax
                ya["imposte_vendite"] += -tax
                rz = realized.setdefault(anno, {}).setdefault(isin, dict(risultato=0.0, imposte=0.0))
                rz["risultato"] += g
                rz["imposte"] += -tax
                sales.append(dict(d=day, isin=isin, classe=r.get("asset_class") or "", nome=r.get("name") or "",
                                  descrizione=(r.get("description") or "")[:120], risultato=round(g, 2), imposte=round(-tax, 2),
                                  quote=round(sold, 6), corrispettivo=round(gross(r) + fee, 2), costo=round(costo_v, 2)))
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
                         costi={k: round(v, 2) for k, v in costs.items()},
                         costi_anno={a: {k: round(v, 2) for k, v in d.items()} for a, d in sorted(per_anno.items())})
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


def controlla_completezza(pos: dict, storia: list, conto: dict, prima: dict) -> list:
    """Motivi per NON aggiornare le posizioni dal CSV (lista vuota = si può). Un'esportazione di un solo periodo darebbe
    quantità sbagliate: la composizione ricostruita deve coincidere con quella già nota (`prima` = carico.json precedente)
    un mese prima della fine dell'importazione precedente (le operazioni societarie arrivano anche giorni dopo la data in
    cui valgono, quindi le ultime settimane possono cambiare senza che manchi nulla)."""
    err = []
    if conto["liquidita"] < -0.01:
        err.append(f"liquidità ricostruita negativa ({conto['liquidita']:.2f} €)")
    fine = prima.get("movimenti_fino_al") or ""
    limite = (date.fromisoformat(fine) - timedelta(days=30)).isoformat() if fine else ""
    note = [g for g in prima.get("storia") or [] if g[0] < limite]
    if not note:
        return err + ["nessuna importazione precedente con cui confrontare la storia: la prima volta serve anche il PDF"]
    giorno, attesa = note[-1]
    trovata = next((c for d, c in reversed(storia) if d <= giorno), {})
    diversi = [i for i in set(attesa) | set(trovata)
               if abs((attesa.get(i) or [0])[0] - (trovata.get(i) or [0])[0]) > max(0.002 * (attesa.get(i) or [0])[0], 1e-4)]
    saldo = lambda c: next((g[2] for g in reversed((c or {}).get("giorni") or []) if g[0] <= giorno), None)
    s0, s1 = saldo(prima.get("conto")), saldo(conto)
    if s0 is not None and (s1 is None or abs(s0 - s1) > 1):
        err.append(f"al {giorno} la liquidità non coincide con la storia già nota: il CSV non sembra completo")
    if diversi:
        err.append(f"al {giorno} {len(diversi)} posizioni non coincidono con la storia già nota: il CSV non sembra completo")
    return err


def aggiorna_portafoglio(pos: dict, prezzi: dict, conto: dict, last: str, portfolio: dict, universe: list, resolver=None) -> dict | None:
    """Nuovo portafoglio.json dalle quantità ricostruite. None se il portafoglio attuale è più recente o già uguale."""
    import fa_import as I
    prev = {p.get("isin"): p for p in portfolio.get("posizioni", [])}
    if str(portfolio.get("aggiornato") or "") > last:
        return None
    ora = {i: p for i, p in pos.items() if p["quantita"] > 1e-5}
    uguali = set(ora) == set(prev) and all(abs(p["quantita"] - float(prev[i].get("quantita") or 0)) <= 1e-4 for i, p in ora.items())
    if uguali and abs(float(portfolio.get("liquidita_eur") or 0) - conto["liquidita"]) < 0.01:
        return None
    parsed = dict(data=last, liquidita=conto["liquidita"], posizioni=[
        dict(isin=i, nome_estratto=p["nome"], descrizione="", quantita=round(p["quantita"], 6),
             prezzo_estratto=(prezzi.get(i) or [[None, (prev.get(i) or {}).get("prezzo_estratto")]])[-1][1]) for i, p in ora.items()])
    return I.merge(parsed, portfolio, universe, **({"resolver": resolver} if resolver else {}),
                   fonte=f"operazioni di Trade Republic (CSV) fino al {last}")


def run(state: Path, keep=False, resolver=None) -> dict:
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
        last = max((r.get("date") or "") for r in rows)
        vecchio = state / "config" / "carico.json"
        prima = json.loads(vecchio.read_text(encoding="utf-8")) if vecchio.exists() else {}
        if last < (prima.get("movimenti_fino_al") or ""):
            raise ValueError(f"il CSV arriva al {last}, quello già importato al {prima['movimenti_fino_al']}: esportane uno nuovo")
        appena = (portfolio.get("estratto") or {}).get("importato_il")  # PDF letto in questo stesso ciclo: fa fede quello
        recente = bool(appena) and (datetime.now(timezone.utc) - datetime.fromisoformat(appena)).total_seconds() < 900
        motivi, nuovo = controlla_completezza(pos, storia, extra["conto"], prima), None
        if not motivi and not recente:
            universe = json.loads((ROOT / "fa_universe.json").read_text(encoding="utf-8"))["strumenti"]
            nuovo = aggiorna_portafoglio(pos, extra["prezzi"], extra["conto"], last, portfolio, universe, resolver)
        if any("non sembra completo" in m for m in motivi) and not recente:
            raise ValueError("; ".join(motivi) + ". Esporta tutte le operazioni dall'inizio, oppure carica anche il PDF del patrimonio netto")
        if nuovo:
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(json.dumps(nuovo, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            portfolio = nuovo
        data, mism = apply(pos, portfolio)
        out = dict(generato=datetime.now(timezone.utc).isoformat(timespec="seconds"), movimenti_fino_al=last,
                   posizioni=data, non_coincidenti=mism, realizzato=realizzato, storia=storia, **extra)
        (state / "config").mkdir(parents=True, exist_ok=True)
        (state / "config" / "carico.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return dict(importato=True, movimenti=len(rows), fino_al=last, posizioni_aggiornate=bool(nuovo),
                    posizioni_non_aggiornate_perche="; ".join(motivi) or None,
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
