FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg intel-media-va-driver vainfo \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY server.py shows_config.py build_html.py build_index.py extract_subs.py check_hallucinations.py clip.py cleanup_cache.py search_template.html manifest.json auth.py login.html suggestions.html settings.html generate_totp_secret.py ./
COPY icons ./icons

# Root yerine çalışan kullanıcı: uygulamanın hiçbir işlemi root gerektirmiyor
# (1024 altı port yok, /dev/dri erişimi grup üyeliğiyle hallediliyor).
# UID 1000, bind-mount'lanan /data dizinine host tarafında chown gerekmeden
# yazabilmek için host kullanıcınızın UID'siyle eşleşmeli -- farklıysa build
# arg'ı override edin.
# RENDER_GID, VAAPI donanım encode için host'taki /dev/dri/renderD128'in
# sahibi "render" grubunun GID'idir; kendi host'unuzda `getent group render`
# ile kontrol edip gerekirse override edin.
ARG RENDER_GID=993
RUN useradd -m -u 1000 appuser \
    && usermod -aG video appuser \
    && groupadd -g ${RENDER_GID} vaapi-render \
    && usermod -aG vaapi-render appuser
USER appuser

ENV DATA_DIR=/data
EXPOSE 8743

CMD ["python3", "server.py"]
