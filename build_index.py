"""Çıkarılan .srt dosyalarını (tüm diziler) tarayıp tek bir arama indeksi (index.json) oluşturur."""
import json
import re
from pathlib import Path

from shows_config import load_shows, data_dir

SUBS_ROOT = data_dir() / "subs"
INDEX_PATH = data_dir() / "index.json"
VIDEO_EXTS = (".mkv", ".mp4")

TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})"
)


def to_seconds(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def parse_srt(srt_path: Path):
    text = srt_path.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\n\s*\n", text.strip())
    entries = []
    for block in blocks:
        lines = block.strip().splitlines()
        if len(lines) < 2:
            continue
        m = None
        line_idx = 0
        for i, line in enumerate(lines):
            m = TIME_RE.search(line)
            if m:
                line_idx = i
                break
        if not m:
            continue
        start = to_seconds(*m.group(1, 2, 3, 4))
        end = to_seconds(*m.group(5, 6, 7, 8))
        content = " ".join(lines[line_idx + 1:]).strip()
        content = re.sub(r"<[^>]+>", "", content)  # basit html/srt tag temizliği
        if content:
            entries.append({"start": start, "end": end, "text": content})
    return entries


def main():
    index = []
    for show in load_shows():
        show_id = show["id"]
        show_name = show["name"]
        video_root = Path(show["video_root"])
        show_subs_root = SUBS_ROOT / show_id
        for srt_path in sorted(show_subs_root.rglob("*.srt")):
            season = srt_path.parent.name
            episode_stem = srt_path.stem
            # Sezon klasörü video_root'un kendisiyle aynı adsa (video dosyası
            # doğrudan video_root'ta, alt klasörsüz) orada da ara.
            video_dirs = [video_root / season] if season != video_root.name else []
            video_dirs.append(video_root)
            video_path = next(
                (d / (episode_stem + ext) for d in video_dirs for ext in VIDEO_EXTS
                 if (d / (episode_stem + ext)).exists()),
                video_root / season / (episode_stem + VIDEO_EXTS[0]),
            )
            entries = parse_srt(srt_path)
            for e in entries:
                index.append({
                    "show": show_id,
                    "show_name": show_name,
                    "season": season,
                    "episode": episode_stem,
                    "video": str(video_path),
                    "start": e["start"],
                    "end": e["end"],
                    "text": e["text"],
                })
            print(f"{show_id}/{season}/{episode_stem}: {len(entries)} satır")

    INDEX_PATH.write_text(json.dumps(index, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"\nToplam {len(index)} altyazı satırı indekslendi -> {INDEX_PATH}")


if __name__ == "__main__":
    main()
