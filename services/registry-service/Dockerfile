FROM python:3.12-slim

RUN pip install --no-cache-dir --only-binary :all: uv==0.13.6

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-build

# Only what the app reads: its Python modules, and the migrations that setup_db.py applies.
COPY *.py ./
COPY migrations ./migrations

# Not root. The app reads /app and writes only where DATABASE_URL points (/tmp in the CI command).
RUN useradd --system --uid 10001 --no-create-home app

ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
# /health checks the database. Python only (no curl in the slim image).
HEALTHCHECK --interval=5s --timeout=3s --start-period=10s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
USER app
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
