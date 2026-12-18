FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini .
RUN mkdir -p /data/market /data/imports \
    && useradd --create-home --uid 10001 kline \
    && chown -R kline:kline /data /app
USER kline
ENV KLINE_DATA_DIR=/data
EXPOSE 8899
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8899"]
