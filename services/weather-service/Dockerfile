FROM python:3.12-slim

RUN pip install --no-cache-dir --only-binary :all: uv==0.13.6

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-build

# Only what the app reads at runtime: its Python modules.
COPY *.py ./

# Not root. The app keeps its forecast cache in memory and writes no files.
RUN useradd --system --uid 10001 --no-create-home app

ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8001
# /health calls nothing (the provider is not checked). Python only (no curl in the slim image).
HEALTHCHECK --interval=5s --timeout=3s --start-period=10s --retries=5 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=2)"]
USER app
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8001"]
