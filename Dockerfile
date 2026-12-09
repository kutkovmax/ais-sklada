FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements-db.txt requirements-api.txt ./
RUN pip install --no-cache-dir -r requirements-api.txt

COPY db ./db
COPY warehouse_db ./warehouse_db
COPY warehouse_api ./warehouse_api
COPY docker/init.sh ./docker/init.sh
COPY examples ./examples

RUN chmod +x /app/docker/init.sh \
    && useradd --create-home --shell /bin/sh appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

CMD ["uvicorn", "warehouse_api.asgi:app", "--host", "0.0.0.0", "--port", "8000"]
