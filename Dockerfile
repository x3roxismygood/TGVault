FROM python:3.15-slim-bookworm
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 drive \
    && mkdir -m 700 -p /state /keys && chown drive:drive /state /keys
COPY drive/ ./drive/
COPY Design/ ./Design/
COPY vendor/cloudreve-ui/ ./vendor/cloudreve-ui/
USER drive
ENV TD_HOME=/state TD_KEY_DIR=/keys TD_LISTEN=0.0.0.0:5212 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
VOLUME /keys
EXPOSE 5212
ENTRYPOINT ["python","-m","drive"]
CMD ["serve"]
