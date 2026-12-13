FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg intel-media-va-driver vainfo \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY server.py shows_config.py build_html.py build_index.py extract_subs.py clip.py cleanup_cache.py search_template.html manifest.json auth.py login.html suggestions.html settings.html generate_totp_secret.py ./
COPY icons ./icons

# Uygulama hiçbir işlem için root gerektirmiyor (1024 altı port yok) --
# root yerine çalışan ayrı bir kullanıcıya geçiyoruz.
RUN useradd -m -u 1000 appuser && usermod -aG video appuser
USER appuser

ENV DATA_DIR=/data
EXPOSE 8743

CMD ["python3", "server.py"]
