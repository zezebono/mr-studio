FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MR_STUDIO_DATA_DIR=/tmp/mr-studio-data

# Install ffmpeg (audio encoding/decoding) and rubberband-cli (optional pitch engine)
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
      ffmpeg \
      rubberband-cli \
      libsndfile1 && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements-web.txt ./
RUN pip install --upgrade pip && pip install -r requirements-web.txt

COPY backend/ ./backend/
COPY frontend/ ./frontend/

# Cloud Run & Render both inject $PORT (default 8000)
EXPOSE 8000
CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
