"""index.json içinde ifade arar; hangi bölüm ve kaçıncı saniyede geçtiğini listeler.

Kullanım:
    python search.py "örnek ifade"
"""
import json
import sys
from pathlib import Path

INDEX_PATH = Path(__file__).parent / "index.json"


def tr_lower(s: str) -> str:
    return s.replace("İ", "i").replace("I", "ı").lower()


def fmt_time(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def main():
    if len(sys.argv) < 2:
        print('Kullanım: python search.py "aranacak ifade"')
        sys.exit(1)
    query = tr_lower(sys.argv[1])

    index = json.loads(INDEX_PATH.read_text(encoding="utf-8"))

    results = [e for e in index if query in tr_lower(e["text"])]

    if not results:
        print("Sonuç bulunamadı.")
        return

    print(f"{len(results)} eşleşme bulundu:\n")
    for e in results:
        print(f"[{e['season']} / {e['episode']}]  {fmt_time(e['start'])} (saniye: {e['start']:.1f})")
        print(f"    \"{e['text']}\"")
        print(f"    video: {e['video']}")
        print()


if __name__ == "__main__":
    main()
