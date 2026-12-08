FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CAPTION_DATA_DIR=/data PORT=8765 CAPTION_INSTALL_DEPS=0
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 caption \
    && mkdir /data && chown caption:caption /data
WORKDIR /app
COPY requirements.txt requirements.lock.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=caption:caption . .
USER caption
EXPOSE 8765
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('SERVER_PORT',os.environ.get('PORT','8765'))+'/api/health',timeout=3)"
CMD ["python", "main.py"]
