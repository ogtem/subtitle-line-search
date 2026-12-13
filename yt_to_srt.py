"""YouTube videosunu indirir + faster-whisper (GPU, kelime-seviyeli zamanlama) ile
Türkçe .srt üretir. Çıktı, extract_subs.py'nin "harici altyazı" olarak otomatik
yakalayacağı şekilde videonun yanına aynı isimle (.srt) yazılır.

Kullanım:
    python yt_to_srt.py <youtube_url> <hedef_klasor> <dosya_adi> [model]

Örnek:
    python yt_to_srt.py https://youtu.be/XXXXXXXXXXX "/path/to/videos/show1" Sahne2

Sonra: shows.json'daki ilgili show'un video_root'una bu klasör zaten işaret
ediyorsa, extract_subs.py -> build_index.py -> build_html.py çalıştırılır.

word_timestamps=True segment sınırlarını kelime bazında hizalar; kapatılırsa
zaman damgaları kaba (yuvarlanmış) çıkar.

Gerekli: yt-dlp (PATH üzerinde, ya da YTDLP_PATH ortam değişkeniyle belirtilen
yolda), ffmpeg, faster-whisper. GPU (CUDA) kullanacaksanız nvidia pip
paketinin (cublas/cudnn/cuda_nvrtc) kurulu olduğu klasörü NVIDIA_DLL_DIR
ortam değişkenine yazın; yoksa WHISPER_DEVICE=cpu ile CPU'da çalıştırın.
"""
import os
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

YTDLP = os.environ.get("YTDLP_PATH", "yt-dlp")

_NVIDIA_DLL_DIR = os.environ.get("NVIDIA_DLL_DIR")
if _NVIDIA_DLL_DIR:
    for _sub in ("cublas\\bin", "cudnn\\bin", "cuda_nvrtc\\bin"):
        _d = os.path.join(_NVIDIA_DLL_DIR, _sub)
        if os.path.isdir(_d):
            os.add_dll_directory(_d)
            os.environ["PATH"] = _d + os.pathsep + os.environ.get("PATH", "")

from faster_whisper import WhisperModel  # noqa: E402

DEVICE = os.environ.get("WHISPER_DEVICE", "cuda")
COMPUTE_TYPE = os.environ.get("WHISPER_COMPUTE_TYPE", "float16" if DEVICE == "cuda" else "int8")


def download_video(url: str, out_dir: Path, stem: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    out_tmpl = str(out_dir / f"{stem}.%(ext)s")
    subprocess.run(
        [YTDLP, "-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/best",
         "--merge-output-format", "mp4", "-o", out_tmpl, url],
        check=True,
    )
    video_path = out_dir / f"{stem}.mp4"
    if not video_path.exists():
        raise FileNotFoundError(f"İndirilen video bulunamadı: {video_path}")
    return video_path


def extract_wav(video_path: Path) -> Path:
    wav_path = video_path.with_suffix(".tmp_audio.wav")
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(video_path), "-ar", "16000", "-ac", "1", "-vn", str(wav_path)],
        check=True, capture_output=True,
    )
    return wav_path


def ts(t: float) -> str:
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    ms = int(round((t - int(t)) * 1000))
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def transcribe_to_srt(wav_path: Path, srt_path: Path, model_size: str = "medium"):
    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getframerate() == 16000 and wf.getnchannels() == 1
        raw = wf.readframes(wf.getnframes())
    audio_np = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    model = WhisperModel(model_size, device=DEVICE, compute_type=COMPUTE_TYPE)
    segments, _ = model.transcribe(audio_np, language="tr", vad_filter=True, word_timestamps=True)

    n = 0
    with srt_path.open("w", encoding="utf-8") as f:
        for seg in segments:
            text = seg.text.strip()
            if not text:
                continue
            n += 1
            f.write(f"{n}\n{ts(seg.start)} --> {ts(seg.end)}\n{text}\n\n")
    return n


def main():
    if len(sys.argv) < 4:
        print(__doc__)
        sys.exit(1)
    url, out_dir, stem = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    model_size = sys.argv[4] if len(sys.argv) > 4 else "medium"

    print(f"[1/3] İndiriliyor: {url}")
    video_path = download_video(url, out_dir, stem)

    print("[2/3] Ses çıkarılıyor...")
    wav_path = extract_wav(video_path)

    print(f"[3/3] Whisper ({model_size}, {DEVICE}) ile transkribe ediliyor...")
    srt_path = video_path.with_suffix(".srt")
    n = transcribe_to_srt(wav_path, srt_path, model_size)
    wav_path.unlink(missing_ok=True)

    print(f"\nBitti: {n} satır -> {srt_path}")
    print("UYARI: Whisper %100 doğru değildir — satırları gözden geçirip düzeltin,")
    print("sonra extract_subs.py -> build_index.py -> build_html.py çalıştırın.")


if __name__ == "__main__":
    main()
