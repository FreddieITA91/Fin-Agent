"""Pubblicazione della pagina: i dati sono cifrati (AES-256-GCM, chiave da PBKDF2-SHA256 della frase segreta).

La pagina statica chiede la frase una volta per dispositivo e decifra nel browser con WebCrypto.
Senza FA_PAGE_KEY il ciclo rifiuta di pubblicare, salvo --plain per l'uso locale.
"""
from __future__ import annotations

import base64
import gzip
import json
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ITERATIONS = 310_000


def encrypt(payload: bytes, passphrase: str) -> dict:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS).derive(passphrase.encode())
    ct = AESGCM(key).encrypt(iv, payload, None)
    b64 = lambda b: base64.b64encode(b).decode()
    return dict(v=1, alg="AES-256-GCM", kdf="PBKDF2-SHA256", iter=ITERATIONS, salt=b64(salt), iv=b64(iv), ct=b64(ct))


def decrypt(blob: dict, passphrase: str) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    d = lambda s: base64.b64decode(s)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=d(blob["salt"]), iterations=blob["iter"]).derive(passphrase.encode())
    return AESGCM(key).decrypt(d(blob["iv"]), d(blob["ct"]), None)


def publish(data: dict, site: Path, plain: bool = False):
    site.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "fa_dashboard.html", site / "index.html")
    for f in (ROOT / "web").glob("*"):  # installazione sul telefono e «Condividi» (manifest, service worker, icone)
        shutil.copyfile(f, site / f.name)
    (site / ".nojekyll").write_text("", encoding="utf-8")
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    key = os.environ.get("FA_PAGE_KEY", "")
    for stale in ("data.json", "data.enc"):
        (site / stale).unlink(missing_ok=True)
    if plain:
        (site / "data.json").write_bytes(raw)
        return "plain"
    if len(key) < 12:
        raise SystemExit("FA_PAGE_KEY assente o più corta di 12 caratteri: pubblicazione rifiutata per non esporre i dati")
    blob = encrypt(gzip.compress(raw, mtime=0), key)
    (site / "data.enc").write_text(json.dumps(blob), encoding="utf-8")
    return "encrypted"
