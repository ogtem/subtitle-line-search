"""search.html'i ve önizleme/klip indirme API'sini sunan yerel sunucu.

Çalıştır:
    python server.py
Sonra tarayıcıda: http://127.0.0.1:8743/search.html
"""
import json
import re
import struct
import subprocess
import threading
import time
import urllib.parse
import uuid
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

import auth
from shows_config import all_video_roots, data_dir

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

# Art arda gelen tıklamalarda aynı anda çok fazla ffmpeg süreci açılıp
# belleği taşırmasın diye (OOM) eşzamanlı ffmpeg sayısını sınırla.
FFMPEG_SEMAPHORE = threading.Semaphore(2)

# Login gerektirmeyen tek yollar: /health izleme (uptime-kuma) için login'siz
# kalmalı, /login kendisi login isteseydi döngü kırılırdı, manifest/icon/robots zararsız.
AUTH_EXEMPT_PATHS = {"/health", "/login", "/manifest.json", "/icons/icon.svg", "/robots.txt"}
LOGIN_PATH = APP_DIR / "login.html"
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


VIDEO_EXTS = (".mkv", ".mp4")


def find_episode_file(episode: str) -> Path:
    episode = episode.strip()
    for root in all_video_roots():
        for ext in VIDEO_EXTS:
            matches = list(root.rglob(f"*{episode}*{ext}"))
            if matches:
                return matches[0]
    raise FileNotFoundError(f"Bölüm bulunamadı: {episode}")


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
        path, qs = self._query()

        user_id = None
        if path not in AUTH_EXEMPT_PATHS:
            user_id = self._current_user()
            if user_id is None:
                if path.startswith("/api/"):
                    return self._send_json(401, {"error": "unauthorized"})
                return self._redirect("/login")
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
        if path in ("/", ""):
            self.send_response(302)
            self.send_header("Location", "/search.html")
            self.end_headers()
            return
        if path == "/search.html":
            return super().do_GET()
        # Ağdaki başkalarının klasörü (klipler, altyazılar, scriptler) listelemesini/okumasını engelle
        self.send_error(404, "Not found")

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
        if self.path == "/api/login":
            return self._handle_login_post()
        if self.path == "/api/likes/toggle":
            return self._handle_likes_toggle_post()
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
            return self._send_json(200, {"ok": True}, {
                "Set-Cookie": f"{auth.COOKIE_NAME}={cookie_value}; Max-Age={7 * 24 * 3600}; "
                              f"Path=/; HttpOnly; SameSite=Lax",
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
            start = max(0.0, start)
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
                    self.send_error(404, "küçük görsel oluşturulamadı")
                    return
                tmp_path.replace(out_path)
            self.serve_bytes(out_path.read_bytes(), "image/jpeg", "public, max-age=31536000, immutable")
        except Exception as e:
            self.send_error(400, str(e))

    def handle_waveform(self, qs):
        try:
            episode = self._q(qs, "episode")
            start = self._q(qs, "start", cast=float)
            end = self._q(qs, "end", cast=float)
            buckets = max(50, min(800, self._q(qs, "buckets", default="300", cast=int)))
            video = find_episode_file(episode)
            start = max(0.0, start)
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
        except Exception as e:
            self.send_error(400, str(e))

    def handle_preview(self, qs):
        try:
            episode = self._q(qs, "episode")
            start = self._q(qs, "start", cast=float)
            end = self._q(qs, "end", cast=float)
            video = find_episode_file(episode)
            start = max(0.0, start)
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
                    self.send_error(500, "önizleme oluşturulamadı")
                    return
                # Atomik rename: yarım/bozuk dosya hiçbir zaman gerçek önbellek
                # yolunda görünmez, iki istek aynı anda gelse bile çakışmaz.
                tmp_path.replace(out_path)
            self.serve_file_with_range(out_path, "video/mp4")
        except Exception as e:
            self.send_error(400, str(e))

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
            start = max(0.0, start)
            dur = max(0.1, end - start)
            name = slugify(name)
            ext = "mp3" if kind == "audio" else "mp4"
            fname = f"{name}.{ext}"
            tmp_out = CACHE_DIR / f"export_{int(time.time() * 1000)}.{ext}"

            cmd = ["ffmpeg", "-y"] + ffmpeg_input_args() + ["-ss", str(start), "-i", str(video), "-t", str(dur)]
            if kind == "audio":
                cmd += ["-vn", "-c:a", "libmp3lame", "-q:a", "2"]
            else:
                cmd += video_encode_args("20") + ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
            cmd += [str(tmp_out)]

            with FFMPEG_SEMAPHORE:
                r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size == 0:
                self.send_error(500, "dışa aktarma başarısız: " + r.stderr[-300:])
                return

            data = tmp_out.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg" if kind == "audio" else "video/mp4")
            self.send_header("Content-Length", str(len(data)))
            quoted = urllib.parse.quote(fname)
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quoted}")
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            self.send_error(400, str(e))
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
