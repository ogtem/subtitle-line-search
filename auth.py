"""Kullanıcı bazlı TOTP girişi, imzalı oturum çerezi ve basit rate limiter — stdlib-only.

.env dosyası (server.py ile aynı klasörde, Docker'da compose'un env_file'ı ile
aynı değişken zaten doldurulmuş olur) SESSION_SECRET'i sağlamalı.
Her kullanıcının kendi TOTP sırrı data_dir()/users.json içinde tutulur
(generate_totp_secret.py <id> <ad> ile eklenir).
"""
import base64
import hashlib
import hmac
import json
import os
import struct
import threading
import time
from collections import deque
from pathlib import Path

from shows_config import data_dir

APP_DIR = Path(__file__).resolve().parent
COOKIE_NAME = "replik_session"
USERS_PATH = data_dir() / "users.json"


def _load_dotenv_if_present(path: Path) -> None:
    """Basit KEY=VALUE .env okuyucu (Windows geliştirme için). Docker'da
    compose'un env_file'ı zaten os.environ'u doldurduğundan, burada var olan
    bir değişkenin üzerine YAZILMAZ."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv_if_present(APP_DIR / ".env")

SESSION_SECRET = os.environ.get("SESSION_SECRET", "").encode("utf-8")

if not SESSION_SECRET:
    raise RuntimeError(
        "SESSION_SECRET ortam değişkeni (ya da .env dosyası) gerekli. "
        "Önce 'python generate_totp_secret.py <id> <ad>' çalıştırıp .env'e SESSION_SECRET satırını ekleyin."
    )


def load_users() -> list[dict]:
    if not USERS_PATH.exists():
        return []
    return json.loads(USERS_PATH.read_text(encoding="utf-8"))


# ---- TOTP (RFC 4226 / 6238, SHA-1, 6 hane, 30s adım) ----

def _hotp(key: bytes, counter: int, digits: int = 6) -> str:
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    truncated = digest[offset:offset + 4]
    code_int = (struct.unpack(">I", truncated)[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code_int).zfill(digits)


def _totp_matches(code: str, secret_b32: str, window: int = 1,
                   step: int = 30, digits: int = 6, for_time: float | None = None) -> bool:
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    counter = int((for_time if for_time is not None else time.time()) // step)
    return any(
        hmac.compare_digest(_hotp(key, counter + offset, digits), code)
        for offset in range(-window, window + 1)
    )


def verify_totp_any_user(code, for_time: float | None = None) -> str | None:
    """Girilen kodu KAYITLI HER kullanıcının kendi sırrına karşı dener;
    eşleşen olursa o kullanıcının id'sini döner, yoksa None. Böylece giriş
    ekranında kullanıcı adı seçmeye gerek kalmaz — kod kimin olduğunu söyler.

    Birden fazla kullanıcı aynı anda aynı kodla eşleşirse kodun kime ait
    olduğu belirsiz demektir; birini rastgele seçmek yerine girişi
    reddediyoruz."""
    code = (code or "").strip()
    if not code.isdigit() or len(code) != 6:
        return None
    matches = [u["id"] for u in load_users() if _totp_matches(code, u["totp_secret"], for_time=for_time)]
    return matches[0] if len(matches) == 1 else None


def user_name(user_id: str) -> str:
    for user in load_users():
        if user["id"] == user_id:
            return user.get("name", user_id)
    return user_id


# ---- İmzalı, durumsuz oturum çerezi (kullanıcı kimliğini de taşır) ----
#
# Çerez durumsuz olduğu için (sunucuda bir oturum listesi yok), sadece
# kullanıcı id + son kullanma zamanını imzalamak TOTP sırrının sıfırlanmasını
# eski çerezlere yansıtamıyordu. Bunun yerine çerezin içine kullanıcının o
# anki "session_epoch" değerini de gömüp her doğrulamada kullanıcının güncel
# değeriyle karşılaştırıyoruz: sıfırlama bu değeri artırınca, o ana kadar
# verilmiş tüm çerezler anında geçersiz olur.

def _current_session_epoch(user_id: str) -> int | None:
    for user in load_users():
        if user["id"] == user_id:
            return int(user.get("session_epoch", 0))
    return None


def make_session_cookie(user_id: str, ttl_seconds: int = 7 * 24 * 3600, now: float | None = None) -> str:
    epoch = _current_session_epoch(user_id) or 0
    expiry = int((now if now is not None else time.time())) + ttl_seconds
    payload = f"{user_id}.{epoch}.{expiry}"
    sig = hmac.new(SESSION_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_cookie(value: str | None, now: float | None = None) -> str | None:
    """Geçerliyse kullanıcı id'sini, değilse None döner."""
    if not value:
        return None
    parts = value.rsplit(".", 3)
    if len(parts) != 4:
        return None
    user_id, epoch_str, expiry_str, sig = parts
    if not user_id or not epoch_str.isdigit() or not expiry_str.isdigit():
        return None
    payload = f"{user_id}.{epoch_str}.{expiry_str}"
    expected = hmac.new(SESSION_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return None
    if int(expiry_str) <= (now if now is not None else time.time()):
        return None
    current_epoch = _current_session_epoch(user_id)
    if current_epoch is None or int(epoch_str) != current_epoch:
        return None
    return user_id


# ---- Rate limiter (bellek içi, sliding window) ----

class RateLimiter:
    def __init__(self, max_requests: int, window_seconds: int):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()
        self._calls_since_sweep = 0

    def allow(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            dq = self._hits.setdefault(key, deque())
            while dq and now - dq[0] > self.window_seconds:
                dq.popleft()
            if len(dq) >= self.max_requests:
                self._maybe_sweep(now)
                return False
            dq.append(now)
            self._maybe_sweep(now)
            return True

    def retry_after(self, key: str) -> int:
        with self._lock:
            dq = self._hits.get(key)
            if not dq:
                return 0
            return max(0, int(self.window_seconds - (time.time() - dq[0])))

    def _maybe_sweep(self, now: float) -> None:
        self._calls_since_sweep += 1
        if self._calls_since_sweep < 200:
            return
        self._calls_since_sweep = 0
        stale = [k for k, dq in self._hits.items() if not dq or now - dq[-1] > self.window_seconds]
        for k in stale:
            del self._hits[k]


def client_identity(headers, client_address) -> str:
    """Gerçek istemci IP'si: tünel/proxy zincirinin ardında CF-Connecting-IP'ye
    güvenmek burada güvenli, çünkü container portu asla 0.0.0.0'a açılmıyor —
    bu header'ı sahteleyip doğrudan sunucuya ulaştırmanın bir yolu yok."""
    cf_ip = (headers.get("CF-Connecting-IP") or "").strip()
    return cf_ip or client_address[0]
