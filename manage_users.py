"""Sunucudaki (homelab/VPS) Replik Arama kullanıcılarını (TOTP girişlerini) SSH üzerinden yönetir.

Çalıştır: python manage_users.py  (ya da manage_users.bat'a tıkla)
QR kodu göstermek için: pip install qrcode

NOT: Aşağıdaki SSH_KEY/HOST/REMOTE_DIR/REMOTE_DATA değerleri yer tutucudur,
kendi ortamınıza göre doldurun.
"""
import os
import re
import shlex
import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

SSH_KEY = os.path.expanduser(r"~\.ssh\id_ed25519_server")
HOST = "user@your-server-host"
REMOTE_DIR = "/opt/stacks/replik-arama"
REMOTE_DATA = "/data/replik-arama"

OTPAUTH_RE = re.compile(r"otpauth://\S+")


def ssh_run(remote_cmd: str) -> str:
    """remote_cmd TEK bir string olarak (shlex.quote ile hazırlanmış) uzak kabuğa gönderilir.
    Çıktıyı hem ekrana basar hem de (QR üretmek için) döner."""
    result = subprocess.run(
        ["ssh", "-i", SSH_KEY, HOST, remote_cmd],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    output = result.stdout + result.stderr
    print(output, end="")
    return output


def run_manager(*args: str) -> str:
    quoted_args = " ".join(shlex.quote(a) for a in args)
    cmd = f"cd {REMOTE_DIR} && DATA_DIR={REMOTE_DATA} python3 generate_totp_secret.py {quoted_args}"
    return ssh_run(cmd)


def show_qr(output: str):
    """Çıktıda bir otpauth:// linki varsa, terminalde taranabilir ASCII QR kodu basar."""
    match = OTPAUTH_RE.search(output)
    if not match:
        return
    try:
        import qrcode
    except ImportError:
        print("(QR kodu görmek için: pip install qrcode)")
        return
    qr = qrcode.QRCode(border=1)
    qr.add_data(match.group(0))
    qr.make()
    print()
    try:
        qr.print_tty()
    except OSError:
        print("(QR için gerçek bir konsolda çalıştır — bu pencerede TTY yok)")
    print()


def main():
    while True:
        print()
        print("==== Replik Arama — Kullanıcı Yönetimi (homelab) ====")
        print("1) Kullanıcıları listele")
        print("2) Yeni kullanıcı ekle (+ QR)")
        print("3) Bir kullanıcının giriş linkini (otpauth + QR) tekrar göster")
        print("4) Kullanıcıyı sil")
        print("5) Sıfırla (sil + taze secret ile yeniden ekle + QR — 'kod hep geçersiz' durumunda kullan)")
        print("6) Çıkış")
        choice = input("Seçim: ").strip()

        if choice == "1":
            run_manager("--list")
        elif choice == "2":
            user_id = input("Kullanıcı id (küçük harf/rakam/_/-, NOKTA YOK): ").strip()
            name = input("Görünen ad: ").strip()
            if not user_id or not name:
                print("id ve ad boş olamaz.")
                continue
            show_qr(run_manager(user_id, name))
        elif choice == "3":
            user_id = input("Kullanıcı id: ").strip()
            show_qr(run_manager("--show", user_id))
        elif choice == "4":
            user_id = input("Silinecek kullanıcı id: ").strip()
            run_manager("--delete", user_id)
        elif choice == "5":
            user_id = input("Kullanıcı id: ").strip()
            name = input("Görünen ad: ").strip()
            if not user_id or not name:
                print("id ve ad boş olamaz.")
                continue
            show_qr(run_manager("--reset", user_id, name))
        elif choice == "6":
            break
        else:
            print("Geçersiz seçim, 1-6 arası bir sayı gir.")


if __name__ == "__main__":
    main()
