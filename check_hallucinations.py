"""Whisper ile otomatik üretilen .srt dosyalarında, modelin GERÇEK diyalog
yerine sessizlik/müzik üstünde ezberlediği kalıpları ("Çeviri ve Altyazı ...",
"...kanalımıza abone olmayı unutmayın" gibi tipik örnekler) ve anormal
derecede uzun tek-blok sürelerini (tek bir kelimenin
14-18 saniye sürdüğü, whisper'ın kendi kelime-zaman tahmininin bozulduğu
vakalar) otomatik tarar. Bir hata değil, SADECE elle gözden geçirme için bir
uyarı listesi üretir -- hiçbir dosyayı değiştirmez, hiçbir şeyi engellemez.
extract_subs.py her çalıştığında otomatik olarak da çağrılır.

Kullanım:
    python check_hallucinations.py              -> subs/ altındaki HER .srt'yi tarar
    python check_hallucinations.py <bir.srt>     -> tek bir dosyayı tarar
"""
import re
import sys
from pathlib import Path

from shows_config import data_dir

SUBS_ROOT = data_dir() / "subs"

SRT_TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2}),(\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}),(\d{3})"
)

# Bilinen whisper halüsinasyonu kalıpları.
HALLUCINATION_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"çeviri\s*(ve)?\s*altyaz",
        r"altyaz\w*\s*çevirisi",
        r"beğenmeyi\s*ve\s*kanal",
        r"abone\s*ol",
        r"kanalımıza\s*abone",
        r"subscene",
        r"opensubtitles",
        r"synced\s*by",
        r"corrected\s*by",
        r"www\.\S+\.(com|net|org)",
    ]
]

# Bu süreyi aşan ve bu kadar kısa metin içeren bloklar, whisper'ın kelime
# zaman tahmininin bozulduğunun (gerçek konuşmanın değil) bir işaretidir.
LONG_SHORT_BLOCK_MAX_CHARS = 20
LONG_SHORT_BLOCK_MIN_SECONDS = 12.0


def _srt_to_seconds(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def _fmt_ts(seconds):
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def scan_srt_file(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8", errors="replace")
    blocks = re.split(r"\n\s*\n", text.strip())
    findings = []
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
            continue
        start = _srt_to_seconds(*m.group(1, 2, 3, 4))
        end = _srt_to_seconds(*m.group(5, 6, 7, 8))
        content = " ".join(lines[line_idx + 1:]).strip()
        if not content:
            continue
        dur = end - start
        matched_pattern = next((p for p in HALLUCINATION_PATTERNS if p.search(content)), None)
        if matched_pattern:
            findings.append({
                "file": path, "start": start, "end": end, "text": content,
                "reason": "bilinen halüsinasyon kalıbı",
            })
        elif dur >= LONG_SHORT_BLOCK_MIN_SECONDS and len(content) <= LONG_SHORT_BLOCK_MAX_CHARS:
            findings.append({
                "file": path, "start": start, "end": end, "text": content,
                "reason": f"şüpheli: {dur:.1f}s süren çok kısa metin ({len(content)} karakter)",
            })
    return findings


def scan_all_and_report() -> int:
    """subs/ altındaki tüm .srt'leri tarar, bulguları stdout'a yazdırır.
    Dönüş değeri bulgu sayısı (0 = temiz) -- hiçbir dosyayı değiştirmez."""
    if not SUBS_ROOT.exists():
        return 0
    all_findings = []
    for srt_path in sorted(SUBS_ROOT.rglob("*.srt")):
        all_findings.extend(scan_srt_file(srt_path))
    if all_findings:
        print(f"\n--- Halüsinasyon taraması: {len(all_findings)} şüpheli satır bulundu ---")
        for f in all_findings:
            rel = f["file"].relative_to(SUBS_ROOT)
            print(f"  {rel} @ {_fmt_ts(f['start'])}-{_fmt_ts(f['end'])}: \"{f['text']}\" ({f['reason']})")
        print("--- Elle gözden geçirip gerekirse .srt'den silin veya düzeltin ---\n")
    return len(all_findings)


def main():
    sys.stdout.reconfigure(encoding="utf-8")  # Windows konsolunda da Türkçe karakterler doğru görünsün
    if len(sys.argv) > 1:
        path = Path(sys.argv[1])
        findings = scan_srt_file(path)
        if not findings:
            print("Temiz, hiçbir şüpheli satır bulunamadı.")
            return
        for f in findings:
            print(f"{_fmt_ts(f['start'])}-{_fmt_ts(f['end'])}: \"{f['text']}\" ({f['reason']})")
    else:
        if scan_all_and_report() == 0:
            print("Temiz, hiçbir şüpheli satır bulunamadı.")


if __name__ == "__main__":
    main()
