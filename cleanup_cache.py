"""video-arac/cache klasörünü temizler (önizlemeler istek üzerine yeniden üretilir, güvenle silinebilir)."""
from shows_config import data_dir

CACHE_DIR = data_dir() / "cache"


def main():
    if not CACHE_DIR.exists():
        print("Önbellek klasörü yok, temizlenecek bir şey bulunamadı.")
        return
    total_bytes = 0
    count = 0
    for f in CACHE_DIR.rglob("*"):
        if f.is_file():
            total_bytes += f.stat().st_size
            f.unlink()
            count += 1
    print(f"{count} dosya silindi, {total_bytes / 1024 / 1024:.1f} MB boşaltıldı.")


if __name__ == "__main__":
    main()
