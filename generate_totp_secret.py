"""Replik Arama kullanıcı/TOTP yönetimi.

Kullanım:
  python generate_totp_secret.py <id> <ad>       -> yeni kullanıcı ekler
  python generate_totp_secret.py --list          -> kayıtlı kullanıcıları listeler
  python generate_totp_secret.py --show <id>     -> bir kullanıcının otpauth linkini tekrar basar
  python generate_totp_secret.py --delete <id>   -> kullanıcıyı siler
  python generate_totp_secret.py --reset <id> <ad> -> silip taze bir secret'la yeniden ekler
                                                      (kod hep geçersiz çıkıyorsa, secret
                                                      yanlış girilmiş olabilir — baştan dene)

(id: küçük harf/rakam/_/- içerebilir, nokta olamaz — oturum çerezinin formatını bozar)
"""
import base64
import json
import re
import secrets
import sys

from shows_config import data_dir

USERS_PATH = data_dir() / "users.json"
ID_RE = re.compile(r"^[a-z0-9_-]+$")


def load_users():
    if USERS_PATH.exists():
        return json.loads(USERS_PATH.read_text(encoding="utf-8"))
    return []


def save_users(users):
    tmp = USERS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(users, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(USERS_PATH)


def otpauth_uri(name: str, secret: str) -> str:
    return f"otpauth://totp/ReplikArama:{name}?secret={secret}&issuer=ReplikArama&digits=6&period=30"


def cmd_list():
    users = load_users()
    if not users:
        print("(kayıtlı kullanıcı yok)")
        return
    for u in users:
        print(f"{u['id']} - {u['name']}")


def cmd_show(user_id: str):
    match = next((u for u in load_users() if u["id"] == user_id), None)
    if not match:
        print(f"HATA: '{user_id}' bulunamadı.")
        sys.exit(1)
    print(otpauth_uri(match["name"], match["totp_secret"]))
    print(f"(elle girişte ham secret: {match['totp_secret']})")


def cmd_add(user_id: str, name: str):
    if not ID_RE.match(user_id):
        print(f"HATA: id sadece küçük harf/rakam/_/- içerebilir, nokta olamaz: {user_id!r}")
        sys.exit(1)
    users = load_users()
    if any(u["id"] == user_id for u in users):
        print(f"HATA: '{user_id}' zaten kayıtlı. Önce --delete ile sil, sonra tekrar çalıştır "
              f"(ya da direkt --reset kullan).")
        sys.exit(1)

    totp_secret = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
    users.append({"id": user_id, "name": name, "totp_secret": totp_secret, "session_epoch": 0})
    save_users(users)

    print(f"'{name}' ({user_id}) users.json'a eklendi: {USERS_PATH}")
    print()
    print("Bu kişiye paylaş (Aegis'e eklesin):")
    print(otpauth_uri(name, totp_secret))
    print(f"(elle girişte ham secret: {totp_secret})")


def cmd_delete(user_id: str):
    users = load_users()
    remaining = [u for u in users if u["id"] != user_id]
    if len(remaining) == len(users):
        print(f"HATA: '{user_id}' bulunamadı.")
        sys.exit(1)
    save_users(remaining)
    print(f"'{user_id}' silindi. Kalan kullanıcılar: {', '.join(u['id'] for u in remaining) or '(yok)'}")


def main():
    args = sys.argv[1:]
    if args[:1] == ["--list"] and len(args) == 1:
        cmd_list()
    elif args[:1] == ["--show"] and len(args) == 2:
        cmd_show(args[1])
    elif args[:1] == ["--delete"] and len(args) == 2:
        cmd_delete(args[1].strip().lower())
    elif args[:1] == ["--reset"] and len(args) == 3:
        user_id, name = args[1].strip().lower(), args[2].strip()
        users = load_users()
        if any(u["id"] == user_id for u in users):
            cmd_delete(user_id)
        cmd_add(user_id, name)
    elif len(args) == 2 and not args[0].startswith("--"):
        cmd_add(args[0].strip().lower(), args[1].strip())
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
