"""Belirtilen bölümden saniye aralığına göre video+ses klibi çıkarır.

Kullanım:
    python clip.py S01E01 231.5 245.0
    python clip.py S01E01 231.5 245.0 --pad 2 --out klip_adi.mp4
    python clip.py S01E01 231.5 245.0 --fast   (hızlı ama kesim keyframe'e yuvarlanabilir)
    python clip.py S01E01 231.5 245.0 --audio-only   (sadece ses, .mp3 çıkarır)
"""
import argparse
import subprocess
from pathlib import Path

from shows_config import all_video_roots, data_dir

OUT_DIR = data_dir() / "clips"


VIDEO_EXTS = (".mkv", ".mp4")


def find_episode_file(episode: str) -> Path:
    """Tam (benzersiz) dosya adı kökü ile eşleştirir — alt dizge araması KULLANMAZ:
    "Sahne" ile "Sahne2" gibi biri diğerinin alt dizgesi olan adlarda substring
    araması yanlış dosyayı bulabilir."""
    episode = episode.strip()
    candidate = Path(episode)
    if candidate.is_file():
        return candidate
    for root in all_video_roots():
        for ext in VIDEO_EXTS:
            for v in root.rglob(f"*{ext}"):
                if v.stem == episode:
                    return v
    raise FileNotFoundError(f"Bölüm bulunamadı: {episode}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("episode", help="örn. S01E01 ya da tam mkv yolu")
    parser.add_argument("start", type=float, help="başlangıç saniyesi")
    parser.add_argument("end", type=float, help="bitiş saniyesi")
    parser.add_argument("--pad", type=float, default=0.0, help="başa/sona eklenecek pay (saniye)")
    parser.add_argument("--out", type=str, default=None, help="çıktı dosya adı")
    parser.add_argument("--fast", action="store_true", help="stream copy (yeniden kodlamadan, keyframe'e yuvarlar)")
    parser.add_argument("--audio-only", action="store_true", help="sadece ses çıkarır (.mp3)")
    args = parser.parse_args()

    video = find_episode_file(args.episode)
    start = max(0.0, args.start - args.pad)
    duration = (args.end - args.start) + 2 * args.pad
    if duration <= 0:
        raise ValueError("end, start'tan büyük olmalı.")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ext = "mp3" if args.audio_only else "mp4"
    out_name = args.out or f"{video.stem}_{args.start:.1f}-{args.end:.1f}.{ext}"
    out_path = OUT_DIR / out_name

    cmd = ["ffmpeg", "-y", "-ss", str(start), "-i", str(video), "-t", str(duration)]
    if args.audio_only:
        cmd += ["-vn", "-c:a", "libmp3lame", "-q:a", "2"]
    elif args.fast:
        cmd += ["-c", "copy"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-c:a", "aac", "-b:a", "192k"]
    cmd += [str(out_path)]

    print("Çalıştırılıyor:", " ".join(f'"{c}"' if " " in c else c for c in cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("HATA:\n", r.stderr[-2000:])
        raise SystemExit(1)
    print(f"\nKlip oluşturuldu: {out_path}")


if __name__ == "__main__":
    main()
