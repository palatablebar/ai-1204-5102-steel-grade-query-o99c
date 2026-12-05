FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    STEEL_QUERY_HOST=0.0.0.0 \
    STEEL_QUERY_PORT=8000 \
    STEEL_QUERY_DB_PATH=/data/steel_grade_query.db \
    STEEL_QUERY_CONFIG_PATH=/app/configs/metallurgy_rules.json

WORKDIR /app

COPY pyproject.toml requirements.txt ./
COPY configs ./configs
COPY src ./src
COPY tests ./tests
COPY sample_data ./sample_data

RUN mkdir -p /data

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).read()"

CMD ["python3", "-m", "steel_grade_query.server", "--host", "0.0.0.0", "--port", "8000"]
