FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    HOST=0.0.0.0 \
    PORT=8080

COPY hearthledger /app/hearthledger
COPY web /app/web

RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 8080

CMD ["python", "-m", "hearthledger", "serve"]
