FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CLOUDSTOCK_STORAGE=json \
    CLOUDSTOCK_DATA_FILE=/data/inventory.json \
    CLOUDSTOCK_ORDERS_FILE=/data/orders.json

WORKDIR /app

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./
COPY frontend/ ./frontend/

RUN addgroup --system cloudstock \
    && adduser --system --ingroup cloudstock --no-create-home cloudstock \
    && mkdir -p /data \
    && chown cloudstock:cloudstock /data

USER cloudstock
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
