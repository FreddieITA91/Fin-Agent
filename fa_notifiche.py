"""Notifiche operative sull'app Android, con Firebase Cloud Messaging (API HTTP v1).

Nello stato privato:
- config/firebase-sa.json   chiave dell'account di servizio Firebase (caricata dall'app, sezione Carica)
- config/notifiche.json     telefoni iscritti: {"dispositivi": [{"token", "nome", "categorie": {...}, "aggiornato"}]}
- storico/notifiche.json    memoria di ciò che è già stato notificato, così ogni avviso arriva una volta sola

A ogni ciclo si confronta lo stato di oggi con la memoria e si notifica solo ciò che è nuovo:
ordini del piano cambiati, dati importati, importazione fallita, allerte nuove, consiglio concluso.
Il primo ciclo con le notifiche attive registra lo stato senza inviare nulla (niente raffica iniziale),
tranne il messaggio di benvenuto ai telefoni appena iscritti.
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

CATEGORIE = {
    "ordini": "Ordini nuovi da fare",
    "dati": "Dati importati",
    "errori": "Problemi con i dati caricati",
    "allerte": "Allerte del portafoglio",
    "consiglio": "Consiglio delle AI",
    "giornata": "Mattina e sera: rapporto e bilancio",
}
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"


def _sig(x) -> str:
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


def _eur(x) -> str:
    return f"{x:,.0f} €".replace(",", ".")


def stato(data) -> dict:
    """Ciò che conta per le notifiche, ridotto a firme confrontabili tra un ciclo e l'altro."""
    C = data.get("consulente") or {}
    Q = C.get("piano") or {}
    f = (Q.get("fasi") or [{}])[0] if Q.get("fasi") else {}
    ordini = sorted({(o.get("tipo"), o.get("t")) for o in f.get("ordini") or []})  # un ordine in più rate conta una volta
    ag = (data.get("portafoglio") or {}).get("aggiornamento") or {}
    err = [x for x in ((ag.get("importazione") or {}).get("errore"), (ag.get("movimenti") or {}).get("errore")) if x]
    err += [f"{d.get('nome')}: {d.get('nota')}" for d in ag.get("da_verificare") or []]
    K = data.get("consiglio") or {}
    st = K.get("stato") or {}
    return dict(
        ordini=_sig(ordini) if ordini else None, ordini_n=len(ordini),
        ordini_testo=", ".join(f"{'Vendi' if t == 'vendita' else 'Compra'} {x}" for t, x in ordini[:4]) + ("…" if len(ordini) > 4 else ""),
        ordini_quando=f.get("quando"),
        dati=ag.get("aggiornato"), dati_fonte=ag.get("fonte"),
        errori=_sig(err) if err else None, errori_testo="; ".join(err)[:200],
        allerte=sorted(_sig([a.get("t"), a.get("testo")]) for a in data.get("allerte") or []),
        allerte_testi={_sig([a.get("t"), a.get("testo")]): a.get("testo") for a in data.get("allerte") or []},
        consiglio=f"{K.get('sessione')}:{st.get('fase')}" if K else None, consiglio_fase=st.get("fase"),
        **_giornata(data),
    )


def _giornata(data) -> dict:
    G = data.get("giornata") or {}
    f = G.get("ultima")
    g = G.get(f) or {}
    if not f or not g.get("quando"):
        return dict(giornata=None)
    return dict(giornata=f"{f}:{g['quando'][:10]}", giornata_fase=f, giornata_testo=g.get("testo") or "")


def eventi(oggi: dict, prima: dict | None) -> list:
    """Notifiche da inviare: (categoria, titolo, testo, sezione dell'app da aprire)."""
    if not prima:
        return []
    out = []
    if oggi["ordini"] and oggi["ordini"] != prima.get("ordini"):
        out.append(("ordini", f"{oggi['ordini_n']} ordin{'e' if oggi['ordini_n'] == 1 else 'i'} da fare",
                    f"{oggi['ordini_testo']} ({(oggi['ordini_quando'] or '').lower()})", "oggi"))
    if oggi["dati"] and oggi["dati"] != prima.get("dati"):
        out.append(("dati", "Dati aggiornati", f"Portafoglio aggiornato dalle {oggi['dati_fonte'] or 'operazioni'}", "portafoglio"))
    if oggi["errori"] and oggi["errori"] != prima.get("errori"):
        out.append(("errori", "Controlla i dati caricati", oggi["errori_testo"], "carica"))
    nuove = [a for a in oggi["allerte"] if a not in set(prima.get("allerte") or [])]
    if nuove:
        t = [oggi["allerte_testi"][a] for a in nuove]
        out.append(("allerte", "Allerta del portafoglio" if len(t) == 1 else f"{len(t)} allerte nuove", "; ".join(t)[:200], "oggi"))
    if oggi["consiglio"] and oggi["consiglio"] != prima.get("consiglio") and oggi["consiglio_fase"] == "chiusa":
        out.append(("consiglio", "Consiglio delle AI concluso", "La valutazione del portafoglio è pronta", "consiglio"))
    if oggi.get("giornata") and oggi["giornata"] != prima.get("giornata"):
        out.append(("giornata", "Rapporto del mattino" if oggi["giornata_fase"] == "mattina" else "Bilancio della giornata",
                    oggi["giornata_testo"][:200], "oggi"))
    return out


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def access_token(sa: dict, post=None) -> str:
    """Token OAuth2 dell'account di servizio (JWT firmato RS256)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    now = int(time.time())
    head = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = _b64(json.dumps({"iss": sa["client_email"], "scope": SCOPE, "aud": sa.get("token_uri") or "https://oauth2.googleapis.com/token",
                              "iat": now, "exp": now + 3600}).encode())
    key = serialization.load_pem_private_key(sa["private_key"].encode(), password=None)
    sig = _b64(key.sign(f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()))
    body = f"grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer&assertion={head}.{claims}.{sig}".encode()
    post = post or _post
    return post(sa.get("token_uri") or "https://oauth2.googleapis.com/token", body, {"Content-Type": "application/x-www-form-urlencoded"})["access_token"]


def _post(url, body: bytes, headers: dict) -> dict:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            det = json.loads(e.read() or b"{}")
        except ValueError:
            det = {}
        raise RuntimeError(json.dumps(dict(status=e.code, errore=det), ensure_ascii=False)[:600]) from None


def messaggio(token, titolo, testo, vai, categoria) -> dict:
    return {"message": {"token": token, "notification": {"title": titolo, "body": testo},
                        "data": {"vai": vai, "categoria": categoria},
                        "android": {"priority": "high", "notification": {"channel_id": "operazioni", "tag": categoria}}}}


def invia(state: Path, data, post=None) -> dict:
    """Invia le notifiche nuove ai telefoni iscritti. Restituisce un riepilogo per la pagina e il registro del ciclo."""
    state = Path(state)
    cfg = state / "config"
    try:
        sa = json.loads((cfg / "firebase-sa.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        sa = None
    try:
        reg = json.loads((cfg / "notifiche.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        reg = {"dispositivi": []}
    devs = [d for d in reg.get("dispositivi") or [] if d.get("token")]
    mem_p = state / "storico" / "notifiche.json"
    try:
        mem = json.loads(mem_p.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        mem = {}
    oggi = stato(data)
    out = dict(configurato=bool(sa), app_configurata=(cfg / "google-services.json").exists(), dispositivi=len(devs),
               inviate=0, errori=[], ultime=mem.get("ultime") or [])
    if not sa or not devs:
        if sa:  # nessun telefono iscritto: si tiene comunque la memoria, così all'iscrizione non arriva il passato
            mem.update(stato=oggi)
            mem_p.parent.mkdir(parents=True, exist_ok=True)
            mem_p.write_text(json.dumps(mem, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return out
    post = post or _post
    tok = access_token(sa, post)
    url = f"https://fcm.googleapis.com/v1/projects/{sa['project_id']}/messages:send"
    head = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json; charset=utf-8"}
    noti = set(mem.get("telefoni") or [])
    ev = eventi(oggi, mem.get("stato"))
    morti, fatte = set(), []
    for d in devs:
        h = _sig(d["token"])
        cat = {**{k: True for k in CATEGORIE}, **(d.get("categorie") or {})}
        lista = [e for e in ev if cat.get(e[0])]
        if h not in noti:
            lista.insert(0, ("benvenuto", "Notifiche attive", f"Riceverai: {', '.join(v.lower() for k, v in CATEGORIE.items() if cat.get(k))}.", "oggi"))
        for c, ti, te, vai in lista:
            try:
                post(url, json.dumps(messaggio(d["token"], ti, te, vai, c), ensure_ascii=False).encode(), head)
                out["inviate"] += 1
                fatte.append(dict(quando=data.get("generato"), categoria=c, titolo=ti, testo=te))
            except RuntimeError as e:
                if '"status": 404' in str(e) or "UNREGISTERED" in str(e):
                    morti.add(d["token"])  # app disinstallata o token scaduto
                else:
                    out["errori"].append(str(e)[:200])
                break
        noti.add(h)
    if morti:
        reg["dispositivi"] = [d for d in reg["dispositivi"] if d.get("token") not in morti]
        (cfg / "notifiche.json").write_text(json.dumps(reg, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        out["dispositivi"] -= len(morti)
    # uniche per titolo nella stessa esecuzione (più telefoni = stesso avviso)
    viste, nuove = set(), []
    for x in fatte:
        if x["titolo"] not in viste:
            viste.add(x["titolo"]); nuove.append(x)
    mem.update(stato=oggi, telefoni=sorted(noti - {_sig(t) for t in morti}), ultime=(nuove + (mem.get("ultime") or []))[:10])
    out["ultime"] = mem["ultime"]
    mem_p.parent.mkdir(parents=True, exist_ok=True)
    mem_p.write_text(json.dumps(mem, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return out
