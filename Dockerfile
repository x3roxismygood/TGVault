FROM python:3.11-slim-bookworm
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 drive \
    && mkdir -m 700 -p /state /keys && chown drive:drive /state /keys
COPY drive/ ./drive/
COPY Design/ ./Design/
COPY vendor/cloudreve-ui/ ./vendor/cloudreve-ui/
COPY LICENSE ./
COPY webcrypto/NOTICE ./webcrypto/
USER drive
ENV TD_HOME=/state TD_KEY_DIR=/keys TD_LISTEN=0.0.0.0:5212 TD_INSTALLATION=docker PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
VOLUME ["/state", "/keys"]
EXPOSE 5212
HEALTHCHECK --interval=30s --timeout=8s --start-period=30s CMD ["python", "-c", "import http.client; c=http.client.HTTPConnection('127.0.0.1',5212,timeout=5); c.request('GET','/api/v4/site/ping'); raise SystemExit(c.getresponse().status not in (200, 307))"]
ENTRYPOINT ["python","-m","drive"]
CMD ["serve"]
