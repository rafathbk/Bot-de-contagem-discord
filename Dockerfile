FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 --create-home counter \
    && mkdir -p /data && chown counter:counter /data
COPY bot.py contagem.py ./
COPY counting_bot ./counting_bot
USER counter
ENV DATABASE_PATH=/data/contagem.db HEALTH_FILE=/data/health.json
CMD ["python", "bot.py"]
