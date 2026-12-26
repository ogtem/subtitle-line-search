"""search.html'i ve önizleme/klip indirme API'sini sunan yerel sunucu.

Çalıştır:
    python server.py
Sonra tarayıcıda: http://127.0.0.1:8743/search.html
"""
import base64
import functools
import json
import os
import re
import secrets
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

import auth
import generate_totp_secret as totp_admin
from shows_config import all_video_roots, data_dir

# shows_config.py'nin kendi kuralı: DATA_DIR ortam değişkeni sadece Docker'da
# (compose.yaml'ın env_file'ıyla) set edilir, Windows'ta "python server.py"
# ile yerel geliştirmede hiç yok. Bunu "production mu" sinyali olarak
# kullanıyoruz -- çerezin Secure bayrağı sadece gerçek dağıtımda (Cloudflare
# Tunnel arkasında, her zaman HTTPS) eklenmeli; yerel http://localhost'ta
# Secure'lu bir çerez tarayıcı tarafından hiç gönderilmez, girişi kırar.
IS_PRODUCTION = bool(os.environ.get("DATA_DIR"))

DATA_DIR = data_dir()
CACHE_DIR = DATA_DIR / "cache" / "previews"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Thumbnail'ler cache/ dışında tutulur: cleanup_cache.py önizleme önbelleğini
# temizlerken bunları silmesin (üretimi pahalı değil ama her defasında yeniden
# üretmek gereksiz; thumbnail'ler değişmez içerik olduğu için kalıcı tutulur).
THUMB_DIR = DATA_DIR / "thumbs"
THUMB_DIR.mkdir(parents=True, exist_ok=True)
THUMB_WIDTH = 160

# Sunucuyla aynı klasörde duran statik PWA dosyaları (koda ait, DATA_DIR'e değil).
APP_DIR = Path(__file__).parent
MANIFEST_PATH = APP_DIR / "manifest.json"
ICON_PATH = APP_DIR / "icons" / "icon.svg"
SW_PATH = APP_DIR / "sw.js"

# Beğeniler artık kullanıcı bazlı ve sunucu tarafında (cihazlar arası senkron,
# ama kullanıcılar birbirininkini görmüyor): {"<user_id>": ["ep|start", ...]}.
LIKES_PATH = DATA_DIR / "likes.json"
LIKES_LOCK = threading.Lock()


def load_likes() -> dict:
    if not LIKES_PATH.exists():
        return {}
    try:
        return json.loads(LIKES_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_likes(likes: dict) -> None:
    tmp = LIKES_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(likes, ensure_ascii=False), encoding="utf-8")
    tmp.replace(LIKES_PATH)


# Öneriler (düzeltmeler) doğrudan yayına girmez, sahibin (OWNER_USER_ID)
# onayından geçer. Hangi bölümlerin düzeltme önerisine açık olduğu artık
# sabit kod değil -- SUGGESTABLE_SCOPES_PATH'teki dinamik liste, sahip
# arayüzden istediği bölüm için bunu açıp kapatabilir (bkz. is_suggestable).
# Varsayılan: 5. sezon (show1/Season 05) -- altyazıları whisper ile otomatik
# üretildi, diğer sezonlar gibi elle hazırlanmadı, hataya en açık içerik.
OWNER_USER_ID = os.environ.get("OWNER_USER_ID", "owner")

SUGGESTIONS_PATH = DATA_DIR / "suggestions.json"
SUGGESTIONS_LOCK = threading.Lock()

SUGGESTABLE_SCOPES_PATH = DATA_DIR / "suggestable_scopes.json"
SUGGESTABLE_LOCK = threading.Lock()
DEFAULT_SUGGESTABLE_SCOPES = [{"show": "show1", "season": "Season 05"}]


def load_suggestable_scopes() -> list:
    if not SUGGESTABLE_SCOPES_PATH.exists():
        return list(DEFAULT_SUGGESTABLE_SCOPES)
    try:
        return json.loads(SUGGESTABLE_SCOPES_PATH.read_text(encoding="utf-8"))
    except Exception:
        return list(DEFAULT_SUGGESTABLE_SCOPES)


def save_suggestable_scopes(scopes: list) -> None:
    tmp = SUGGESTABLE_SCOPES_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(scopes, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SUGGESTABLE_SCOPES_PATH)


def is_suggestable(show: str, season: str, episode: str, scopes: list) -> bool:
    """scopes: her biri {"show","episode"} (tek bölüm), {"show","season"}
    (bütün sezon) veya sadece {"show"} (bütün dizi/kategori) şeklinde --
    herhangi biri eşleşirse True."""
    for sc in scopes:
        if sc.get("show") != show:
            continue
        if "episode" in sc:
            if sc["episode"] == episode:
                return True
            continue
        if "season" in sc:
            if sc["season"] == season:
                return True
            continue
        return True  # sadece "show" verilmiş -- bütün dizi/kategori açık


def load_suggestions() -> list:
    if not SUGGESTIONS_PATH.exists():
        return []
    try:
        return json.loads(SUGGESTIONS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_suggestions(items: list) -> None:
    tmp = SUGGESTIONS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SUGGESTIONS_PATH)


SRT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})"
)

# Bir "düzeltme önerisi" tek bir diyalog satırı olmalı. İçine boş satır (SRT
# blok ayracı) veya kendi zaman damgası gömülürse, apply_suggestion_to_srt
# bunu yazdığında .srt'ye GİZLİCE İKİNCİ, sahibin hiç onaylamadığı bir blok
# eklenmiş olur -- sonraki build_index.py bunu bağımsız bir replik olarak
# indeksler. Sahip tek bir metin değişikliği onayladığını sanırken, aslında
# istenen herhangi bir zaman damgasında sahte içerik enjekte edilebilir.
# Tek satırlık düz metin dışında her şeyi reddediyoruz.
def _is_safe_suggestion_text(text: str) -> bool:
    return bool(text) and "\n" not in text and not SRT_TIME_RE.search(text)


def _srt_to_seconds(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def _seconds_to_srt_ts(t: float) -> str:
    t = max(0.0, t)
    whole = int(t)
    ms = int(round((t - whole) * 1000))
    if ms >= 1000:  # yuvarlama taşması (örn. 1.9996 -> 2000ms)
        whole += 1
        ms -= 1000
    h, rem = divmod(whole, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def apply_suggestion_to_srt(item: dict) -> bool:
    """Onaylanan öneriyi, ilgili bölümün kaynak .srt'sindeki eşleşen bloğa
    yazar. Zaman damgaları frontend'e 1 ondalığa yuvarlanmış gittiği için
    (build_html.py) ham .srt'nin daha hassas değerleriyle tolerans içinde
    eşleştirilir; metin de ayrıca karşılaştırılarak yanlış bloğa yazma riski
    azaltılır."""
    if not _is_safe_suggestion_text(item["suggested_text"]):
        return False
    srt_path = DATA_DIR / "subs" / item["show"] / item["season"] / f"{item['episode']}.srt"
    if not srt_path.exists():
        return False
    text = srt_path.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\n\s*\n", text.strip())
    out_blocks = []
    applied = False
    for b in blocks:
        lines = b.strip().splitlines()
        m = None
        line_idx = 0
        for i, line in enumerate(lines):
            m = SRT_TIME_RE.search(line)
            if m:
                line_idx = i
                break
        if not m:
            out_blocks.append(b)
            continue
        start = _srt_to_seconds(*m.group(1, 2, 3, 4))
        end = _srt_to_seconds(*m.group(5, 6, 7, 8))
        content = " ".join(lines[line_idx + 1:]).strip()
        if (not applied
                and abs(start - item["start"]) < 0.15
                and abs(end - item["end"]) < 0.15
                and content == item["original_text"]):
            new_start = item.get("new_start", start)
            new_end = item.get("new_end", end)
            ts_line = f"{_seconds_to_srt_ts(new_start)} --> {_seconds_to_srt_ts(new_end)}"
            out_blocks.append("\n".join(lines[:line_idx] + [ts_line, item["suggested_text"]]))
            applied = True
        else:
            out_blocks.append(b)
    if not applied:
        return False
    srt_path.write_text("\n\n".join(out_blocks) + "\n\n", encoding="utf-8")
    return True


def rebuild_index_and_html() -> None:
    subprocess.run([sys.executable, str(APP_DIR / "build_index.py")], check=False, cwd=str(APP_DIR))
    subprocess.run([sys.executable, str(APP_DIR / "build_html.py")], check=False, cwd=str(APP_DIR))

# Art arda gelen tıklamalarda aynı anda çok fazla ffmpeg süreci açılıp
# belleği taşırmasın diye (OOM) eşzamanlı ffmpeg sayısını sınırla.
FFMPEG_SEMAPHORE = threading.Semaphore(2)

# Login gerektirmeyen tek yollar: /health izleme (uptime-kuma) için login'siz
# kalmalı, /login kendisi login isteseydi döngü kırılırdı, manifest/icon/robots zararsız.
AUTH_EXEMPT_PATHS = {"/health", "/login", "/manifest.json", "/icons/icon.svg", "/robots.txt", "/sw.js"}
LOGIN_PATH = APP_DIR / "login.html"
SUGGESTIONS_HTML_PATH = APP_DIR / "suggestions.html"
SETTINGS_HTML_PATH = APP_DIR / "settings.html"
ROBOTS_TXT = b"User-agent: *\nDisallow: /\n"

# Rate limit'ler: giriş denemesi sıkı, thumbnail (scroll sırasında toplu/lazy-load
# ile normal şekilde sık istek) gevşek, ağır ffmpeg uç noktaları (preview/export/
# waveform) orta seviye. Bu, FFMPEG_SEMAPHORE'un (eşzamanlılık sınırı) yerini
# tutmaz — istek SIKLIĞINI sınırlar, ayrı bir eksen.
LOGIN_LIMITER = auth.RateLimiter(max_requests=5, window_seconds=300)
THUMB_LIMITER = auth.RateLimiter(max_requests=120, window_seconds=60)
MEDIA_LIMITER = auth.RateLimiter(max_requests=30, window_seconds=60)

# Homelab'da (Linux + Intel iGPU) donanım hızlandırmalı encode kullan;
# Windows'ta (geliştirme ortamı) VAAPI cihazı yok, yazılımsal encode'a düş.
VAAPI_DEVICE = Path("/dev/dri/renderD128")
USE_VAAPI = VAAPI_DEVICE.exists()


def video_encode_args(qp: str, prefilter: str | None = None) -> list:
    """Encode (kodlama) argümanlarını döner: VAAPI varsa donanımsal, yoksa libx264.
    prefilter: VAAPI'ye yüklemeden önce uygulanacak ek video filtresi (örn. ölçekleme)."""
    if USE_VAAPI:
        vf = f"{prefilter},format=nv12,hwupload" if prefilter else "format=nv12,hwupload"
        return ["-vf", vf, "-c:v", "h264_vaapi", "-qp", qp]
    args = ["-c:v", "libx264", "-preset", "fast", "-crf", str(int(qp) - 2)]
    if prefilter:
        args = ["-vf", prefilter] + args
    return args


def ffmpeg_input_args() -> list:
    if USE_VAAPI:
        return ["-vaapi_device", str(VAAPI_DEVICE)]
    return []

INVALID_FS_CHARS = re.compile(r'[\\/:*?"<>|\r\n]')

# İstemci (tarayıcı sekmesi kapatma, video'dan uzaklaşma vb.) bağlantıyı yarıda
# kesince yazma sırasında bu hatalar oluşur; başka yapılacak bir şey yok,
# sessizce yut — send_error ile ölü soket'e tekrar yazmaya çalışmak ikinci
# (bu kez yakalanmayan) bir hataya yol açardı.
CLIENT_GONE = (BrokenPipeError, ConnectionResetError)

# http.server, HTTP status satırını latin-1 ile encode ediyor (RFC 7230 reason
# phrase'i ASCII varsayar). Hata mesajımız Türkçe karakter (ö, ü, ş, ı, ğ, ç)
# içerirse UnicodeEncodeError fırlatıyor -- bu da send_error'ın KENDİSİNİ
# çökertip isteği 502'ye düşürür. Mesajı göndermeden önce
# latin-1'e sığdırıp (sığmayan karakterleri "?" ile değiştirip) bu sınıf
# hatayı tamamen ortadan kaldırıyoruz.
def _ascii_safe(message: str) -> str:
    return message.encode("latin-1", errors="replace").decode("latin-1")


VIDEO_EXTS = (".mkv", ".mp4")


def find_episode_file(episode: str) -> Path:
    """Tam (benzersiz) dosya adı kökü ile eşleştirir — alt dizge araması KULLANMAZ:
    "Sahne" ile "Sahne2" gibi biri diğerinin alt dizgesi olan adlarda substring
    araması yanlış dosyayı bulabilir."""
    episode = episode.strip()
    for root in all_video_roots():
        for ext in VIDEO_EXTS:
            for candidate in root.rglob(f"*{ext}"):
                if candidate.stem == episode:
                    return candidate
    raise FileNotFoundError(f"Bölüm bulunamadı: {episode}")


@functools.lru_cache(maxsize=None)
def get_video_duration(video: Path) -> float:
    """ffprobe ile video süresini bir kere alıp önbellekte tutar. start/end
    değerleri bu değere clamp edilmeden önce, örn. end=999999999 gibi bir
    istek ffmpeg'e olduğu gibi gidip tüm bölümü gereksiz yere yeniden
    kodlatıp sınırsız kaynak tüketimine yol açabilirdi. Video dosyaları
    oluşturulduktan sonra değişmediği için süresiz önbellek güvenli."""
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
        capture_output=True, text=True,
    )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return float("inf")  # ffprobe başarısız olursa clamp uygulanmaz, eski davranışa düşülür


def slugify(text: str, maxlen: int = 70) -> str:
    text = INVALID_FS_CHARS.sub("", text).strip()
    text = re.sub(r"\s+", "_", text)
    return text[:maxlen] or "klip"


def extract_peaks(raw_pcm: bytes, buckets: int) -> list:
    """Ham s16le PCM baytlarını buckets adet [min,max] örneğine indirger (-1..1 aralığında)."""
    n_samples = len(raw_pcm) // 2
    if n_samples == 0:
        return []
    samples = struct.unpack(f"<{n_samples}h", raw_pcm[: n_samples * 2])
    bucket_size = max(1, n_samples // buckets)
    peaks = []
    for i in range(0, n_samples, bucket_size):
        chunk = samples[i:i + bucket_size]
        peaks.append([round(min(chunk) / 32768.0, 3), round(max(chunk) / 32768.0, 3)])
    return peaks


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(DATA_DIR), **kw)

    def log_message(self, fmt, *args):
        pass

    def _query(self):
        parsed = urllib.parse.urlparse(self.path)
        return parsed.path, urllib.parse.parse_qs(parsed.query)

    def _q(self, qs, key, default=None, cast=str):
        v = qs.get(key, [default])[0]
        if v is None:
            return default
        return cast(v)

    def _current_user(self) -> str | None:
        """Geçerli oturum çerezi varsa kullanıcı id'sini, yoksa None döner."""
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        morsel = jar.get(auth.COOKIE_NAME)
        return auth.verify_session_cookie(morsel.value if morsel else None)

    def _redirect(self, location: str):
        self.send_response(302)
        self.send_header("Location", location)
        self.end_headers()

    def send_error_tr(self, code: int, message: str | None = None):
        """send_error'ın Türkçe karakterli mesajlarda çökmeyen hali -- bkz. _ascii_safe."""
        self.send_error(code, _ascii_safe(message) if message is not None else None)

    def _send_json(self, status: int, obj: dict, extra_headers: dict | None = None):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            self._do_GET()
        except CLIENT_GONE:
            pass

    def _do_GET(self):
        path, qs = self._query()

        user_id = None
        if path not in AUTH_EXEMPT_PATHS:
            user_id = self._current_user()
            if user_id is None:
                if path.startswith("/api/"):
                    return self._send_json(401, {"error": "unauthorized"})
                # Giriş sonrası kaldığı yere dönebilsin diye (paylaşılan sahne linki gibi)
                # istenen asıl adresi next olarak taşıyoruz. self.path her zaman "/" ile
                # başladığı için (ham istek hedefi) açık yönlendirme riski yok.
                return self._redirect("/login?next=" + urllib.parse.quote(self.path, safe=""))
            client_key = auth.client_identity(self.headers, self.client_address)
            if path == "/api/thumb" and not THUMB_LIMITER.allow(client_key):
                return self._send_json(429, {"error": "rate_limited"},
                                        {"Retry-After": str(THUMB_LIMITER.retry_after(client_key))})
            if path in ("/api/preview", "/api/export", "/api/waveform") and not MEDIA_LIMITER.allow(client_key):
                return self._send_json(429, {"error": "rate_limited"},
                                        {"Retry-After": str(MEDIA_LIMITER.retry_after(client_key))})

        if path == "/login":
            return self.serve_bytes(LOGIN_PATH.read_bytes(), "text/html; charset=utf-8", "no-store")
        if path == "/robots.txt":
            return self.serve_bytes(ROBOTS_TXT, "text/plain", "public, max-age=86400")
        if path == "/api/likes":
            with LIKES_LOCK:
                likes = load_likes().get(user_id, [])
            return self._send_json(200, {"likes": likes})
        if path == "/api/me":
            return self._send_json(200, {"user_id": user_id, "is_owner": user_id == OWNER_USER_ID})
        if path == "/suggestions.html":
            if user_id != OWNER_USER_ID:
                self.send_error_tr(403, "Yetkisiz")
                return
            return self.serve_bytes(SUGGESTIONS_HTML_PATH.read_bytes(), "text/html; charset=utf-8", "no-store")
        if path == "/settings.html":
            if user_id != OWNER_USER_ID:
                self.send_error_tr(403, "Yetkisiz")
                return
            return self.serve_bytes(SETTINGS_HTML_PATH.read_bytes(), "text/html; charset=utf-8", "no-store")
        if path == "/api/users/list":
            if user_id != OWNER_USER_ID:
                return self._send_json(403, {"error": "forbidden"})
            users = totp_admin.load_users()
            return self._send_json(200, {"users": [{"id": u["id"], "name": u["name"]} for u in users]})
        if path == "/api/shows-structure":
            if user_id != OWNER_USER_ID:
                return self._send_json(403, {"error": "forbidden"})
            try:
                flat = json.loads((DATA_DIR / "index.json").read_text(encoding="utf-8"))
            except Exception:
                flat = []
            structure = {}
            for e in flat:
                show = e["show"]
                s = structure.setdefault(show, {"name": e.get("show_name", show), "seasons": {}})
                s["seasons"].setdefault(e["season"], set()).add(e["episode"])
            out = {
                show: {"name": info["name"], "seasons": {season: sorted(eps) for season, eps in info["seasons"].items()}}
                for show, info in structure.items()
            }
            return self._send_json(200, {"shows": out})
        if path == "/api/suggestions/list":
            if user_id != OWNER_USER_ID:
                return self._send_json(403, {"error": "forbidden"})
            with SUGGESTIONS_LOCK:
                items = load_suggestions()
            return self._send_json(200, {"suggestions": items})
        if path == "/api/suggestable/list":
            with SUGGESTABLE_LOCK:
                scopes = load_suggestable_scopes()
            return self._send_json(200, {"scopes": scopes})
        if path == "/api/edited-lines":
            # Zaten onaylanmış düzeltmelerin GÜNCEL (yeni) konumu -- arayüz bunu
            # kalem ikonunu çift çizgili gösterip "bu satır zaten düzeltildi"
            # demek için kullanıyor.
            with SUGGESTIONS_LOCK:
                items = load_suggestions()
            edited = [
                {
                    "show": it["show"], "season": it["season"], "episode": it["episode"],
                    "start": it.get("new_start", it["start"]), "end": it.get("new_end", it["end"]),
                }
                for it in items if it.get("status") == "approved"
            ]
            return self._send_json(200, {"items": edited})
        if path == "/health":
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/preview":
            return self.handle_preview(qs)
        if path == "/api/export":
            return self.handle_export(qs)
        if path == "/api/thumb":
            return self.handle_thumb(qs)
        if path == "/api/waveform":
            return self.handle_waveform(qs)
        if path == "/manifest.json":
            return self.serve_bytes(MANIFEST_PATH.read_bytes(), "application/json", "no-store")
        if path == "/icons/icon.svg":
            return self.serve_bytes(ICON_PATH.read_bytes(), "image/svg+xml", "public, max-age=86400")
        if path == "/sw.js":
            # Kök yoldan servis edilmeli ki varsayılan scope "/" olsun (manifest.json'daki scope ile eşleşsin).
            return self.serve_bytes(SW_PATH.read_bytes(), "application/javascript", "no-store")
        if path in ("/", ""):
            self.send_response(302)
            self.send_header("Location", "/search.html")
            self.end_headers()
            return
        if path == "/search.html":
            return super().do_GET()
        # Ağdaki başkalarının klasörü (klipler, altyazılar, scriptler) listelemesini/okumasını engelle
        self.send_error_tr(404, "Not found")

    def _read_json_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length else b""
        try:
            return json.loads(body)
        except Exception:
            return {}

    def do_POST(self):
        try:
            self._do_POST()
        except CLIENT_GONE:
            pass

    def _do_POST(self):
        if self.path == "/api/login":
            return self._handle_login_post()
        if self.path == "/api/likes/toggle":
            return self._handle_likes_toggle_post()
        if self.path == "/api/suggest":
            return self._handle_suggest_post()
        if self.path == "/api/suggestions/resolve":
            return self._handle_suggestions_resolve_post()
        if self.path == "/api/suggestable/toggle":
            return self._handle_suggestable_toggle_post()
        if self.path == "/api/users/add":
            return self._handle_users_add_post()
        if self.path == "/api/users/delete":
            return self._handle_users_delete_post()
        if self.path == "/api/users/reset":
            return self._handle_users_reset_post()
        return self.send_error(404)

    def _handle_login_post(self):
        client_key = auth.client_identity(self.headers, self.client_address)
        if not LOGIN_LIMITER.allow(client_key):
            return self._send_json(429, {"error": "too_many_attempts"},
                                    {"Retry-After": str(LOGIN_LIMITER.retry_after(client_key))})

        code = str(self._read_json_body().get("code", ""))
        user_id = auth.verify_totp_any_user(code)
        if user_id:
            cookie_value = auth.make_session_cookie(user_id)
            secure_attr = "; Secure" if IS_PRODUCTION else ""
            return self._send_json(200, {"ok": True}, {
                "Set-Cookie": f"{auth.COOKIE_NAME}={cookie_value}; Max-Age={7 * 24 * 3600}; "
                              f"Path=/; HttpOnly; SameSite=Lax{secure_attr}",
            })
        return self._send_json(401, {"ok": False, "error": "invalid_code"})

    def _handle_likes_toggle_post(self):
        user_id = self._current_user()
        if user_id is None:
            return self._send_json(401, {"error": "unauthorized"})
        line_id = str(self._read_json_body().get("id", "")).strip()
        if not line_id:
            return self._send_json(400, {"error": "missing_id"})
        with LIKES_LOCK:
            likes = load_likes()
            user_likes = set(likes.get(user_id, []))
            if line_id in user_likes:
                user_likes.discard(line_id)
                liked = False
            else:
                user_likes.add(line_id)
                liked = True
            likes[user_id] = sorted(user_likes)
            save_likes(likes)
        return self._send_json(200, {"liked": liked})

    def _handle_suggest_post(self):
        user_id = self._current_user()
        if user_id is None:
            return self._send_json(401, {"error": "unauthorized"})
        body = self._read_json_body()
        show = str(body.get("show", "")).strip()
        season = str(body.get("season", "")).strip()
        episode = str(body.get("episode", "")).strip()
        try:
            start = float(body.get("start"))
            end = float(body.get("end"))
            new_start = float(body.get("new_start", start))
            new_end = float(body.get("new_end", end))
        except (TypeError, ValueError):
            return self._send_json(400, {"error": "invalid_time"})
        original_text = str(body.get("original_text", "")).strip()
        suggested_text = str(body.get("suggested_text", "")).strip()
        if not episode or not original_text or not suggested_text:
            return self._send_json(400, {"error": "missing_fields"})
        if not _is_safe_suggestion_text(suggested_text):
            return self._send_json(400, {"error": "invalid_text"})
        # Arayüz bu düzeltme butonunu zaten sadece sahibin açtığı bölümlerde
        # gösteriyor; burada da sunucu tarafında zorunlu kılınır -- API
        # doğrudan çağrılsa bile açılmamış bir bölüme dokunulamaz.
        with SUGGESTABLE_LOCK:
            scopes = load_suggestable_scopes()
        if not is_suggestable(show, season, episode, scopes):
            return self._send_json(403, {"error": "suggestions_not_enabled_for_this_line"})
        if new_end <= new_start:
            return self._send_json(400, {"error": "invalid_time"})
        text_changed = suggested_text != original_text
        time_changed = abs(new_start - start) > 0.05 or abs(new_end - end) > 0.05
        if not text_changed and not time_changed:
            return self._send_json(400, {"error": "no_change"})
        with SUGGESTIONS_LOCK:
            items = load_suggestions()
            items.append({
                "id": uuid.uuid4().hex,
                "show": show, "season": season, "episode": episode,
                "start": start, "end": end,
                "new_start": new_start, "new_end": new_end,
                "original_text": original_text, "suggested_text": suggested_text,
                "submitted_by": user_id, "submitted_at": time.time(),
                "status": "pending",
            })
            save_suggestions(items)
        return self._send_json(200, {"ok": True})

    def _handle_suggestable_toggle_post(self):
        """Sahip, düzeltme önerisini 3 seviyeden birinde arayüzden doğrudan
        açıp kapatabilir: tek bölüm ("episode"), bütün sezon ("season") ya da
        bütün dizi/kategori ("show"). Her seviye kendi tam eşleşen kaydını
        açıp kapatır -- örn. sezon seviyesinde kapatmak, o sezondaki tek tek
        bölümler için ayrıca açılmış kayıtları SİLMEZ (ayrı, kasıtlı tutuldu)."""
        user_id = self._current_user()
        if user_id != OWNER_USER_ID:
            return self._send_json(403, {"error": "forbidden"})
        body = self._read_json_body()
        show = str(body.get("show", "")).strip()
        level = str(body.get("level", "episode")).strip()
        season = str(body.get("season", "")).strip()
        episode = str(body.get("episode", "")).strip()
        if not show or level not in ("episode", "season", "show"):
            return self._send_json(400, {"error": "missing_fields"})
        if level == "episode":
            if not episode:
                return self._send_json(400, {"error": "missing_fields"})
            target = {"show": show, "episode": episode}
        elif level == "season":
            if not season:
                return self._send_json(400, {"error": "missing_fields"})
            target = {"show": show, "season": season}
        else:
            target = {"show": show}
        with SUGGESTABLE_LOCK:
            scopes = load_suggestable_scopes()
            existing = next((sc for sc in scopes if sc == target), None)
            if existing:
                scopes.remove(existing)
            else:
                scopes.append(target)
            save_suggestable_scopes(scopes)
            enabled = is_suggestable(show, season, episode, scopes)
        return self._send_json(200, {"enabled": enabled, "level": level})

    def _handle_users_add_post(self):
        if self._current_user() != OWNER_USER_ID:
            return self._send_json(403, {"error": "forbidden"})
        body = self._read_json_body()
        new_id = str(body.get("id", "")).strip().lower()
        name = str(body.get("name", "")).strip()
        if not totp_admin.ID_RE.match(new_id) or not name:
            return self._send_json(400, {"error": "invalid_input"})
        users = totp_admin.load_users()
        if any(u["id"] == new_id for u in users):
            return self._send_json(409, {"error": "already_exists"})
        secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
        users.append({"id": new_id, "name": name, "totp_secret": secret, "session_epoch": 0})
        totp_admin.save_users(users)
        return self._send_json(200, {
            "ok": True, "id": new_id, "name": name,
            "otpauth_uri": totp_admin.otpauth_uri(name, secret), "secret": secret,
        })

    def _handle_users_delete_post(self):
        if self._current_user() != OWNER_USER_ID:
            return self._send_json(403, {"error": "forbidden"})
        body = self._read_json_body()
        target_id = str(body.get("id", "")).strip()
        if target_id == OWNER_USER_ID:
            return self._send_json(400, {"error": "cannot_delete_owner"})
        users = totp_admin.load_users()
        remaining = [u for u in users if u["id"] != target_id]
        if len(remaining) == len(users):
            return self._send_json(404, {"error": "not_found"})
        totp_admin.save_users(remaining)
        return self._send_json(200, {"ok": True})

    def _handle_users_reset_post(self):
        """'Şifre değiştirme' burada TOTP sırrını yenilemek demek -- parola yok,
        6 haneli kod zaten her 30s değişiyor; sırrı yenilemek eski kodu/QR'ı geçersiz
        kılıp kullanıcıya yeni bir tane verir (örn. telefon değişti/sır unutuldu)."""
        if self._current_user() != OWNER_USER_ID:
            return self._send_json(403, {"error": "forbidden"})
        body = self._read_json_body()
        target_id = str(body.get("id", "")).strip()
        users = totp_admin.load_users()
        match = next((u for u in users if u["id"] == target_id), None)
        if not match:
            return self._send_json(404, {"error": "not_found"})
        secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
        match["totp_secret"] = secret
        # session_epoch'u artırmak, bu kullanıcının o ana kadar alınmış TÜM
        # oturum çerezlerini anında geçersiz kılar (bkz. auth.py) -- sırrı
        # sıfırlamanın "erişimi gerçekten kes" anlamına gelmesini sağlar.
        match["session_epoch"] = int(match.get("session_epoch", 0)) + 1
        totp_admin.save_users(users)
        return self._send_json(200, {
            "ok": True, "id": target_id, "name": match["name"],
            "otpauth_uri": totp_admin.otpauth_uri(match["name"], secret), "secret": secret,
        })

    def _handle_suggestions_resolve_post(self):
        user_id = self._current_user()
        if user_id != OWNER_USER_ID:
            return self._send_json(403, {"error": "forbidden"})
        body = self._read_json_body()
        sid = str(body.get("id", ""))
        action = str(body.get("action", ""))
        if action not in ("approve", "reject"):
            return self._send_json(400, {"error": "invalid_action"})
        with SUGGESTIONS_LOCK:
            items = load_suggestions()
            item = next((it for it in items if it["id"] == sid and it["status"] == "pending"), None)
            if item is None:
                return self._send_json(404, {"error": "not_found"})
            if action == "approve":
                if not apply_suggestion_to_srt(item):
                    item["status"] = "failed"
                    save_suggestions(items)
                    return self._send_json(500, {"error": "srt_update_failed"})
                item["status"] = "approved"
            else:
                item["status"] = "rejected"
            save_suggestions(items)
        if action == "approve":
            rebuild_index_and_html()
        return self._send_json(200, {"ok": True})

    def serve_bytes(self, data: bytes, content_type: str, cache_control: str = "no-store"):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        self.end_headers()
        self.wfile.write(data)

    def handle_thumb(self, qs):
        try:
            episode = self._q(qs, "episode")
            start = self._q(qs, "start", cast=float)
            video = find_episode_file(episode)
            start = min(max(0.0, start), get_video_duration(video))
            key = f"{video.stem}_{start:.2f}".replace(".", "_")
            out_path = THUMB_DIR / f"{key}.jpg"
            if not out_path.exists():
                tmp_path = THUMB_DIR / f".tmp-{uuid.uuid4().hex}.jpg"
                cmd = [
                    "ffmpeg", "-y", "-ss", str(start), "-i", str(video),
                    "-frames:v", "1", "-vf", f"scale={THUMB_WIDTH}:-2", "-q:v", "4",
                    str(tmp_path),
                ]
                with FFMPEG_SEMAPHORE:
                    r = subprocess.run(cmd, capture_output=True)
                if r.returncode != 0 or not tmp_path.exists() or tmp_path.stat().st_size == 0:
                    tmp_path.unlink(missing_ok=True)
                    self.send_error_tr(404, "küçük görsel oluşturulamadı")
                    return
                tmp_path.replace(out_path)
            self.serve_bytes(out_path.read_bytes(), "image/jpeg", "public, max-age=31536000, immutable")
        except CLIENT_GONE:
            pass
        except Exception as e:
            self.send_error_tr(400, str(e))

    def handle_waveform(self, qs):
        try:
            episode = self._q(qs, "episode")
            start = self._q(qs, "start", cast=float)
            end = self._q(qs, "end", cast=float)
            buckets = max(50, min(800, self._q(qs, "buckets", default="300", cast=int)))
            video = find_episode_file(episode)
            duration = get_video_duration(video)
            start = min(max(0.0, start), duration)
            end = min(end, duration)
            dur = max(0.3, end - start)
            key = f"{video.stem}_{start:.2f}_{dur:.2f}".replace(".", "_")
            out_path = CACHE_DIR / f"{key}.waveform.json"
            if not out_path.exists():
                tmp_path = CACHE_DIR / f".tmp-{uuid.uuid4().hex}.waveform.json"
                cmd = [
                    "ffmpeg", "-ss", str(start), "-t", str(dur), "-i", str(video),
                    "-map", "0:a:0?", "-ac", "1", "-ar", "8000", "-f", "s16le", "-",
                ]
                with FFMPEG_SEMAPHORE:
                    r = subprocess.run(cmd, capture_output=True)
                # Ses akışı yoksa/ffmpeg hata verirse 500 yerine boş peaks: trim bar
                # işlevi bozulmasın, sadece görsel dalga çizilmesin.
                peaks = extract_peaks(r.stdout, buckets) if r.returncode == 0 else []
                tmp_path.write_text(json.dumps({"peaks": peaks}), encoding="utf-8")
                tmp_path.replace(out_path)
            self.serve_bytes(out_path.read_bytes(), "application/json")
        except CLIENT_GONE:
            pass
        except Exception as e:
            self.send_error_tr(400, str(e))

    def handle_preview(self, qs):
        try:
            episode = self._q(qs, "episode")
            start = self._q(qs, "start", cast=float)
            end = self._q(qs, "end", cast=float)
            video = find_episode_file(episode)
            duration = get_video_duration(video)
            start = min(max(0.0, start), duration)
            end = min(end, duration)
            dur = max(0.3, end - start)
            key = f"{video.stem}_{start:.2f}_{dur:.2f}".replace(".", "_")
            out_path = CACHE_DIR / f"{key}.mp4"
            if not out_path.exists():
                tmp_path = CACHE_DIR / f".tmp-{uuid.uuid4().hex}.mp4"
                cmd = (
                    ["ffmpeg", "-y"] + ffmpeg_input_args()
                    + ["-ss", str(start), "-i", str(video), "-t", str(dur)]
                    + video_encode_args("26", prefilter="scale=854:-2")
                    + ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(tmp_path)]
                )
                with FFMPEG_SEMAPHORE:
                    r = subprocess.run(cmd, capture_output=True, text=True)
                if r.returncode != 0 or not tmp_path.exists() or tmp_path.stat().st_size == 0:
                    tmp_path.unlink(missing_ok=True)
                    self.send_error_tr(500, "önizleme oluşturulamadı")
                    return
                # Atomik rename: yarım/bozuk dosya hiçbir zaman gerçek önbellek
                # yolunda görünmez, iki istek aynı anda gelse bile çakışmaz.
                tmp_path.replace(out_path)
            self.serve_file_with_range(out_path, "video/mp4")
        except CLIENT_GONE:
            pass
        except Exception as e:
            self.send_error_tr(400, str(e))

    def serve_file_with_range(self, path: Path, content_type: str):
        """<video> etiketinin seekable (atlanabilir) olarak görmesi için Range desteği gerekir."""
        file_size = path.stat().st_size
        range_header = self.headers.get("Range")
        if range_header:
            m = re.match(r"bytes=(\d*)-(\d*)", range_header)
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start_b = int(m.group(1))
                    end_b = int(m.group(2)) if m.group(2) else file_size - 1
                else:
                    # bytes=-N -> son N bayt
                    start_b = max(0, file_size - int(m.group(2)))
                    end_b = file_size - 1
                end_b = min(end_b, file_size - 1)
                if start_b > end_b or start_b >= file_size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.end_headers()
                    return
                length = end_b - start_b + 1
                self.send_response(206)
                self.send_header("Content-Type", content_type)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start_b}-{end_b}/{file_size}")
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(path, "rb") as f:
                    f.seek(start_b)
                    self.wfile.write(f.read(length))
                return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(file_size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with open(path, "rb") as f:
            self.wfile.write(f.read())

    def handle_export(self, qs):
        tmp_out = None
        try:
            episode = self._q(qs, "episode")
            start = self._q(qs, "start", cast=float)
            end = self._q(qs, "end", cast=float)
            kind = self._q(qs, "kind", default="video")
            name = self._q(qs, "name", default="klip")
            video = find_episode_file(episode)
            duration = get_video_duration(video)
            start = min(max(0.0, start), duration)
            end = min(end, duration)
            dur = max(0.1, end - start)
            name = slugify(name)
            ext = "mp3" if kind == "audio" else "mp4"
            fname = f"{name}.{ext}"
            # uuid4: thumb/waveform/preview'ın kullandığı aynı desen -- sadece
            # milisaniyeye dayanan bir ad, aynı anda gelen iki export isteği
            # çakışıp birinin çıktısını diğerine okutabilir.
            tmp_out = CACHE_DIR / f".tmp-export-{uuid.uuid4().hex}.{ext}"

            cmd = ["ffmpeg", "-y"] + ffmpeg_input_args() + ["-ss", str(start), "-i", str(video), "-t", str(dur)]
            if kind == "audio":
                cmd += ["-vn", "-c:a", "libmp3lame", "-q:a", "2"]
            else:
                cmd += video_encode_args("20") + ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
            cmd += [str(tmp_out)]

            with FFMPEG_SEMAPHORE:
                r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size == 0:
                self.send_error_tr(500, "dışa aktarma başarısız: " + r.stderr[-300:])
                return

            data = tmp_out.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg" if kind == "audio" else "video/mp4")
            self.send_header("Content-Length", str(len(data)))
            quoted = urllib.parse.quote(fname)
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quoted}")
            self.end_headers()
            self.wfile.write(data)
        except CLIENT_GONE:
            pass
        except Exception as e:
            self.send_error_tr(400, str(e))
        finally:
            if tmp_out is not None:
                try:
                    tmp_out.unlink(missing_ok=True)
                except Exception:
                    pass


def cleanup_stray_tmp_files():
    """Önceki bir OOM/çökme sırasında yarım kalmış .tmp-* dosyalarını temizle."""
    for directory in (CACHE_DIR, THUMB_DIR):
        for f in directory.glob(".tmp-*"):
            try:
                f.unlink()
            except OSError:
                pass


# Önizleme/waveform önbelleği (CACHE_DIR) bu süreden eski ise otomatik silinir —
# kullanıcı elle cleanup_cache çalıştırmayı unutsa bile disk şişmesin. Her şey
# zaten istek geldiğinde yeniden üretiliyor, silmek veri kaybı değil.
# Thumbnail'lere (THUMB_DIR) kasıtlı olarak dokunulmuyor — kalıcı tutulmaları
# bilinçli bir tasarım kararı (bkz. THUMB_DIR tanımındaki yorum).
CACHE_TTL_SECONDS = 7 * 24 * 3600
CACHE_SWEEP_INTERVAL = 3600


def cache_janitor():
    while True:
        time.sleep(CACHE_SWEEP_INTERVAL)
        now = time.time()
        try:
            for f in CACHE_DIR.glob("*"):
                if f.is_file() and not f.name.startswith(".tmp-") and now - f.stat().st_mtime > CACHE_TTL_SECONDS:
                    f.unlink(missing_ok=True)
        except OSError:
            pass


def main():
    cleanup_stray_tmp_files()
    threading.Thread(target=cache_janitor, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", 8743), Handler)
    print("Sunucu çalışıyor: http://127.0.0.1:8743/search.html")
    print("Aynı ağdaki başka bir cihazdan erişim için start.bat'ı kullanın (IP adresini gösterir).")
    server.serve_forever()


if __name__ == "__main__":
    main()
