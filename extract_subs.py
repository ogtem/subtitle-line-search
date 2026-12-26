"""Tüm dizilerin/filmlerin videolarından Türkçe altyazıyı .srt olarak çıkarır.

Önce videonun yanında aynı isimde bir .srt var mı diye bakar (harici altyazı,
örn. gömülü altyazısı olmayan filmler); yoksa ffprobe/ffmpeg ile gömülü
akıştan çıkarır."""
import shutil
import subprocess
import json
import re
from pathlib import Path

from shows_config import load_shows, data_dir
import check_hallucinations

SUBS_ROOT = data_dir() / "subs"
VIDEO_EXTS = (".mkv", ".mp4")


def find_turkish_subtitle_stream(mkv_path: Path) -> int | None:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries",
         "stream=index,codec_name:stream_tags=language:stream_disposition=forced,default",
         "-of", "json", str(mkv_path)],
        capture_output=True, text=True
    )
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    if not streams:
        return None

    def is_forced(s):
        return s.get("disposition", {}).get("forced", 0) == 1

    # 1) tur etiketli, forced olmayan
    for s in streams:
        if s.get("tags", {}).get("language") == "tur" and not is_forced(s):
            return s["index"]
    # 2) forced olmayan herhangi bir altyazı (genelde reklam/logo "forced" olarak işaretlenir)
    for s in streams:
        if not is_forced(s):
            return s["index"]
    # 3) hepsi forced ise ilkini kullan
    return streams[0]["index"]


def main():
    total = 0
    skipped = 0
    for show in load_shows():
        show_id = show["id"]
        video_root = Path(show["video_root"])
        season_dirs = sorted(d for d in video_root.iterdir() if d.is_dir())
        # Sezon alt klasörü olmayan diziler/filmler (örn. tek bir film dosyası
        # doğrudan video_root'ta): video_root'un kendisini de bir "sezon" say.
        has_root_videos = any(
            True for ext in VIDEO_EXTS for _ in video_root.glob(f"*{ext}")
        )
        if has_root_videos:
            season_dirs = [video_root] + season_dirs
        for season_dir in season_dirs:
            season_name = season_dir.name
            out_dir = SUBS_ROOT / show_id / season_name
            out_dir.mkdir(parents=True, exist_ok=True)
            videos = sorted(
                v for ext in VIDEO_EXTS for v in season_dir.glob(f"*{ext}")
            )
            for video in videos:
                out_srt = out_dir / (video.stem + ".srt")
                if out_srt.exists() and out_srt.stat().st_size > 0:
                    skipped += 1
                    continue
                sibling_srt = video.with_suffix(".srt")
                if sibling_srt.exists():
                    shutil.copy(sibling_srt, out_srt)
                    total += 1
                    print(f"OK (harici altyazı): {show_id}/{season_name}/{video.name} -> {out_srt.name}")
                    continue
                idx = find_turkish_subtitle_stream(video)
                if idx is None:
                    print(f"UYARI: altyazı bulunamadı -> {video.name}")
                    continue
                # global stream index -> ffmpeg "0:<idx>" olarak kullanılabilir
                r = subprocess.run(
                    ["ffmpeg", "-y", "-i", str(video), "-map", f"0:{idx}", str(out_srt)],
                    capture_output=True, text=True
                )
                if r.returncode != 0 or not out_srt.exists():
                    print(f"HATA: {video.name} -> {r.stderr[-500:]}")
                    continue
                total += 1
                print(f"OK: {show_id}/{season_name}/{video.name} -> {out_srt.name}")
    print(f"\nTamamlandı. Yeni çıkarılan: {total}, zaten vardı: {skipped}")
    # Whisper halüsinasyonlarını otomatik tara (sadece bilgilendirme, hiçbir
    # şeyi engellemez/değiştirmez) -- bkz. check_hallucinations.py.
    check_hallucinations.scan_all_and_report()


if __name__ == "__main__":
    main()
