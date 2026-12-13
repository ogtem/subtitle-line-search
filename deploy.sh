#!/usr/bin/env bash
# Replik Arama'yı bir sunucuya deploy eder: dosyaları kopyalar, image'ı
# yeniden build eder, search.html'i şablondan üretir, sağlık kontrolü bekler.
# Kullanım:  bash deploy.sh
#
# Dockerfile'daki dosyalar COPY ile image'a gömülür (bind-mount değil);
# search_template.html/settings.html gibi dosyalar container'a ancak image
# yeniden build edilince girer -- bu yüzden "docker compose up -d --build"
# burada bilerek kullanılıyor, sadece dosya kopyalamak yetmez.
set -euo pipefail
cd "$(dirname "$0")"

HOST=${DEPLOY_HOST:-homelab}
REMOTE_DIR=${DEPLOY_DIR:-/opt/stacks/replik-arama}
KEY=${DEPLOY_SSH_KEY:-~/.ssh/id_ed25519}

# Dockerfile'ın COPY satırından okunuyor ki ileride oraya dosya eklenince
# deploy.sh güncellemeyi unutma riski kalmasın.
APP_FILES=$(grep -m1 '^COPY ' Dockerfile | sed -E 's/^COPY //; s/ \.\/$//')

echo "==> Kopyalanıyor: $APP_FILES Dockerfile compose.yaml shows.json icons/"
scp -i "$KEY" -O $APP_FILES Dockerfile compose.yaml shows.json "$HOST:$REMOTE_DIR/"
scp -i "$KEY" -O -r icons "$HOST:$REMOTE_DIR/"

echo "==> Image yeniden build ediliyor, container ayağa kaldırılıyor..."
ssh -i "$KEY" "$HOST" "cd $REMOTE_DIR && docker compose up -d --build"

echo "==> search.html şablondan yeniden üretiliyor..."
ssh -i "$KEY" "$HOST" "cd $REMOTE_DIR && docker compose exec replik-arama python3 build_html.py"

echo "==> Sağlık kontrolü bekleniyor..."
for i in $(seq 1 15); do
  status=$(ssh -i "$KEY" "$HOST" "docker inspect replik-arama --format '{{.State.Health.Status}}'")
  echo "   [$i/15] $status"
  if [ "$status" = "healthy" ]; then
    echo "==> Deploy tamam, container healthy."
    exit 0
  fi
  sleep 2
done

echo "==> UYARI: 30 saniye içinde healthy olmadı. Logları kontrol et:"
echo "    ssh -i $KEY $HOST \"docker logs replik-arama --tail 50\""
exit 1
