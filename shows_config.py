"""Dizi tanımlarını (shows.json) okur ve kalıcı veri dizinini (DATA_DIR) belirler.

Şimdilik tek dizi var. İkinci dizi eklendiğinde yapılacak tek şey shows.json'a
yeni bir kayıt eklemek olacak; dosya bulma (find_episode_file) zaten tüm
dizilerin video klasörlerini dolaşıyor. extract_subs.py / build_index.py gibi
"tek diziyi işleyen" scriptler ise ikinci dizi geldiğinde all_video_roots()
üzerinde döngüye çevrilecek.

DATA_DIR: üretilen/kalıcı veriler (subs/, index.json, search.html, cache/, clips/)
nerede duracak. Windows'ta script'le aynı klasör (varsayılan); Docker'da
ortam değişkeni DATA_DIR=/data ile /data/<servis> volume'üne yönlendirilir.
"""
import json
import os
from pathlib import Path

SHOWS_CONFIG = Path(__file__).parent / "shows.json"


def load_shows():
    return json.loads(SHOWS_CONFIG.read_text(encoding="utf-8"))


def all_video_roots():
    return [Path(s["video_root"]) for s in load_shows()]


def primary_video_root():
    return all_video_roots()[0]


def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", str(Path(__file__).parent)))
