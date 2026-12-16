"""Scheda fiscale: plusvalenze e minusvalenze secondo il fisco italiano, per il tab «Scheda fiscale» e il consiglio.

Regole (persona fisica residente, regime amministrato o dichiarativo):
- azioni, ETC/ETN, certificati e titoli di Stato diretti: plusvalenze e minusvalenze sono **redditi diversi**;
  le plusvalenze si compensano con le minusvalenze dell'anno e dei quattro anni precedenti («zainetto»);
- ETF e fondi (OICR): le plusvalenze sono **redditi di capitale**, tassate per intero e non compensabili;
  le minusvalenze invece sono redditi diversi e vanno nello zainetto;
- aliquota 26%, 12,5% sui titoli di Stato (negli ETF di titoli di Stato la quota agevolata riduce la base imponibile:
  qui si usa il 12,5% come approssimazione per gli ETF governativi);
- imposta di bollo (o IVAFE se il conto è estero in regime dichiarativo): 0,2% l'anno sul valore dei titoli.
Fonti: TUIR art. 44 e 67; The Bull ep. 65 e 330 (vedi studi/approfondimento_the_bull.md, sezione 7).
"""
from __future__ import annotations

from datetime import date

ALIQUOTA = 0.26
ALIQUOTA_STATO = 0.125
BOLLO = 0.002
ANNI_ZAINETTO = 4


def natura(m: dict | None) -> dict:
    """Natura fiscale di uno strumento dai metadati dell'universo (classe, gruppo, nome, campo opzionale «fisco»)."""
    m = m or {}
    classe, gruppo, nome = m.get("classe") or "", m.get("gruppo") or "", (m.get("nome") or "").lower()
    f = (m.get("fisco") or "").lower()
    if f == "titolo_stato" or classe == "Titolo di Stato":
        return dict(codice="diversi", etichetta="Titolo di Stato: redditi diversi", aliquota=ALIQUOTA_STATO, compensabile=True)
    if f == "etc" or classe == "Azione" or (classe == "Materie prime" and (" etc" in f" {nome}" or "fisico" in nome or "physical" in nome)):
        lab = "Azione: redditi diversi" if classe == "Azione" else "ETC/ETN: redditi diversi"
        return dict(codice="diversi", etichetta=lab, aliquota=ALIQUOTA, compensabile=True)
    if classe == "Cripto":
        return dict(codice="diversi", etichetta="Cripto: redditi diversi (aliquota da verificare)", aliquota=ALIQUOTA, compensabile=True)
    if gruppo == "Obbligazioni governative":
        return dict(codice="capitale", etichetta="ETF di titoli di Stato: redditi di capitale (base ridotta)", aliquota=ALIQUOTA_STATO, compensabile=False)
    return dict(codice="capitale", etichetta="ETF/fondo: redditi di capitale", aliquota=ALIQUOTA, compensabile=False)


def zainetto(minusvalenze, today: date):
    """Minusvalenze pregresse ancora utilizzabili, dalla più vecchia, con la scadenza (31/12 del quarto anno dopo)."""
    out = []
    for z in minusvalenze or []:
        imp, anno = float(z.get("importo") or 0), int(z.get("anno") or today.year)
        if imp > 0 and anno + ANNI_ZAINETTO >= today.year:
            out.append(dict(anno=anno, importo=round(imp, 2), scade=f"{anno + ANNI_ZAINETTO}-12-31",
                            giorni=(date(anno + ANNI_ZAINETTO, 12, 31) - today).days))
    return sorted(out, key=lambda z: z["anno"])


def scheda(port, meta, profile, carico=None, piano=None, today: date | None = None):
    """Riepilogo fiscale del portafoglio: latenti per posizione, zainetto, capacità di compensazione, realizzato, bollo."""
    today = today or date.today()
    pos, tot = [], dict(plus_compensabili=0.0, plus_non_compensabili=0.0, minus_latenti=0.0, imposta_latente=0.0)
    for p in (port or {}).get("posizioni", []):
        n = natura(meta.get(p["t"]))
        lat = p.get("risultato") if p.get("costo") else None
        imp = round(max(0.0, lat) * n["aliquota"], 2) if lat is not None else None
        if lat is not None:
            if lat < 0:
                tot["minus_latenti"] += -lat
            elif n["compensabile"]:
                tot["plus_compensabili"] += lat
            else:
                tot["plus_non_compensabili"] += lat
            tot["imposta_latente"] += imp or 0
        giorni = None
        if p.get("data_acquisto"):
            try:
                giorni = (today - date.fromisoformat(str(p["data_acquisto"])[:10])).days
            except ValueError:
                pass
        pos.append(dict(t=p["t"], nome=p.get("nome"), valore=p.get("valore"), costo=p.get("costo"), latente=lat,
                        latente_pct=p.get("risultato_pct"), natura=n["codice"], etichetta=n["etichetta"],
                        aliquota=n["aliquota"], compensabile=n["compensabile"], imposta_latente=imp,
                        dividendi=p.get("dividendi_eur"), giorni=giorni))
    z = zainetto(profile.get("_minusvalenze"), today)
    zt = sum(x["importo"] for x in z)
    usabili = zt + tot["minus_latenti"]
    assorbibili = min(usabili, tot["plus_compensabili"])
    inutilizzate = max(0.0, usabili - tot["plus_compensabili"])
    titoli = sum(p.get("valore") or 0 for p in (port or {}).get("posizioni", []))
    real = []
    for anno, per in sorted(((carico or {}).get("realizzato") or {}).items()):
        r = dict(anno=int(anno), plus_diversi=0.0, plus_capitale=0.0, minus=0.0, imposte=0.0)
        for isin, v in per.items():
            m = next((x for x in meta.values() if x.get("isin") == isin), None)
            g = float(v.get("risultato") or 0)
            r["imposte"] += float(v.get("imposte") or 0)
            if g < 0:
                r["minus"] += -g
            elif natura(m)["compensabile"]:
                r["plus_diversi"] += g
            else:
                r["plus_capitale"] += g
        real.append({k: round(v, 2) if isinstance(v, float) else v for k, v in r.items()})
    avvisi = []
    for x in z:
        if x["giorni"] <= 400:
            avvisi.append(f"Minusvalenze del {x['anno']} ({x['importo']:.0f} €) scadono il {x['scade'][8:10]}/{x['scade'][5:7]}/{x['scade'][:4]}: "
                          "si usano solo con plusvalenze di azioni, ETC o titoli di Stato realizzate entro quella data.")
    if inutilizzate > 50 and tot["plus_compensabili"] < usabili:
        avvisi.append(f"{inutilizzate:.0f} € di minusvalenze (zainetto e perdite latenti) non trovano plusvalenze compensabili: "
                      "le plusvalenze degli ETF non le assorbono. Solo azioni, ETC e titoli di Stato diretti possono usarle.")
    if today.month == 12:
        avvisi.append("Fine anno: raccolte di minusvalenze o vendite in guadagno da compensare in quest'anno fiscale vanno fatte "
                      "con qualche seduta di margine: verifica con il broker quale data conta (contratto o regolamento, due giorni dopo).")
    return dict(
        posizioni=sorted(pos, key=lambda x: (x["latente"] is None, -(x["latente"] or 0))),
        totali={k: round(v, 2) for k, v in tot.items()},
        zainetto=z, zainetto_totale=round(zt, 2),
        compensazione=dict(usabili=round(usabili, 2), assorbibili=round(assorbibili, 2),
                           risparmio_potenziale=round(assorbibili * ALIQUOTA, 2), inutilizzate=round(inutilizzate, 2)),
        bollo_annuo=round(titoli * BOLLO, 2), realizzato=real,
        dividendi=round(sum(p.get("dividendi_eur") or 0 for p in (port or {}).get("posizioni", [])), 2),
        piano=piano, avvisi=avvisi, regole_versione="2026-12",
    )
