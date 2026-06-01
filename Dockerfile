# Smart Mapping pipeline — Cloud Run Job container.
# Build context = repo root:  docker build -f Dockerfile .
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    SMART_MAPPING_DATA_DIR=/app/input

WORKDIR /app

# Dependencies first (better layer caching).
COPY smart_mapping/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# App: the package, CLI, knowledge base, and reference data (self-contained).
COPY smart_mapping/smart_mapping ./smart_mapping
COPY smart_mapping/kb ./kb
COPY smart_mapping/cli.py .
COPY input ./input

# Cloud Run Job supplies the args, e.g.:  batch gs://.../file.xlsx --standalone x --cloud
ENTRYPOINT ["python", "cli.py"]
