"""index.json'u bölüm bazlı sıkıştırıp search.html içine gömer (dosya:// olarak doğrudan açılabilsin)."""
import json
from pathlib import Path

from shows_config import data_dir

INDEX_PATH = data_dir() / "index.json"
HTML_OUT = data_dir() / "search.html"
TEMPLATE_PATH = Path(__file__).parent / "search_template.html"


def main():
    flat = json.loads(INDEX_PATH.read_text(encoding="utf-8"))

    episodes = {}
    order = []
    for e in flat:
        key = (e["season"], e["episode"])
        if key not in episodes:
            episodes[key] = {
                "show": e.get("show", "show1"),
                "showName": e.get("show_name", "Ana dizi"),
                "season": e["season"],
                "episode": e["episode"],
                "video": e["video"],
                "lines": [],
            }
            order.append(key)
        episodes[key]["lines"].append([round(e["start"], 1), round(e["end"], 1), e["text"]])

    compact = [episodes[k] for k in order]
    data_json = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    data_json = data_json.replace("</", "<\\/")  # </script> kaçışı

    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    html = template.replace("__DATA_JSON__", data_json)
    HTML_OUT.write_text(html, encoding="utf-8")
    print(f"{len(compact)} bölüm, {sum(len(e['lines']) for e in compact)} satır gömüldü -> {HTML_OUT}")
    print(f"Dosya boyutu: {HTML_OUT.stat().st_size / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
