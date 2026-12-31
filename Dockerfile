FROM python:3.12-slim

RUN apt-get update && apt-get install -y \
    curl tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN python backend/migration_bundle.py > /app/migrations.sha256 && python -m compileall -q backend
ENTRYPOINT ["sh", "backend/start.sh"]

RUN mkdir -p /app/data/images /app/data/images_jp /app/data/deck_json_exports /app/data/battle-contract

EXPOSE 5000

CMD ["python", "backend/app.py"]
