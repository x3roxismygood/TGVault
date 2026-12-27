FROM python:3.11-slim-bookworm
WORKDIR /app
COPY requirements.txt install_cloudreve.py ./
RUN pip install --no-cache-dir -r requirements.txt \
    && python install_cloudreve.py /usr/local/bin \
    && useradd --create-home --uid 10001 drive \
    && mkdir -p /state && chown drive:drive /state
COPY drive/ ./drive/
USER drive
ENV TD_HOME=/state TD_LISTEN=0.0.0.0:5212 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 5212
ENTRYPOINT ["python","-m","drive"]
CMD ["serve"]
