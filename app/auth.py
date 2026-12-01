"""Login satu akun admin. Ganti username/password = semua sesi lain keluar (versi sesi naik)."""
import hashlib
import hmac
import secrets
import time

from . import config, store

COOKIE = "cetakin_sid"


def hash_pw(pw: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    h = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32).hex()
    return f"scrypt${salt}${h}"


def check_pw(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_pw(pw, salt).split("$")[2], h)


def init_account():
    with store.LOCK:
        a = store.S["acct"]
        env = f"{config.ADMIN_USER}\n{config.ADMIN_PASSWORD}"
        # akun selalu mengikuti environment: berubah di CasaOS = langsung berlaku saat container start
        env_new = bool(config.ADMIN_PASSWORD) and not (a.get("envsig") and check_pw(env, a["envsig"]))
        if not a.get("hash") or config.RESET_PASSWORD or env_new:
            pw = config.ADMIN_PASSWORD
            if not pw:
                pw = secrets.token_urlsafe(9)
                print(f"\n*** Password admin awal: {pw}  (set ADMIN_PASSWORD di CasaOS) ***\n", flush=True)
            store.S["acct"] = {"user": config.ADMIN_USER, "hash": hash_pw(pw), "ver": int(a.get("ver", 0)) + 1,
                               "envsig": hash_pw(env) if config.ADMIN_PASSWORD else ""}
            store.S["sessions"] = {}
            store.save()


def login(user: str, pw: str) -> str | None:
    a = store.S["acct"]
    if not (hmac.compare_digest(user.strip().lower(), a["user"].lower()) and check_pw(pw, a["hash"])):
        return None
    sid = secrets.token_urlsafe(32)
    with store.LOCK:
        store.S["sessions"][sid] = {"ver": a["ver"], "exp": time.time() + config.SESSION_DAYS * 86400}
        _gc()
        store.save()
    return sid


def _gc():
    now = time.time()
    ver = store.S["acct"]["ver"]
    for k in [k for k, v in store.S["sessions"].items() if v["exp"] < now or v["ver"] != ver]:
        store.S["sessions"].pop(k, None)


def valid(sid: str | None) -> bool:
    if not sid:
        return False
    v = store.S["sessions"].get(sid)
    return bool(v and v["exp"] > time.time() and v["ver"] == store.S["acct"]["ver"])


def logout(sid: str | None):
    with store.LOCK:
        store.S["sessions"].pop(sid or "", None)
        store.save()


def change(sid: str, user: str, pw: str | None) -> int:
    """Ganti akun. Sesi pemanggil tetap masuk, sesi lain (HP, browser lain) keluar."""
    with store.LOCK:
        a = store.S["acct"]
        a["user"] = user
        if pw:
            a["hash"] = hash_pw(pw)
        a["ver"] += 1
        store.S["sessions"] = {sid: {"ver": a["ver"], "exp": time.time() + config.SESSION_DAYS * 86400}}
        store.save()
        return a["ver"]


_fails: dict[str, list[float]] = {}


def throttled(ip: str) -> bool:
    now = time.time()
    lst = [t for t in _fails.get(ip, []) if now - t < 300]
    _fails[ip] = lst
    return len(lst) >= 10


def failed(ip: str):
    _fails.setdefault(ip, []).append(time.time())
