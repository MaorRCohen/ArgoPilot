FROM python:3.12-slim

RUN pip install --no-cache-dir --only-binary :all: uv==0.13.6

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-build

# Only what the app reads at runtime: its Python modules and crop_profiles.json (read by profiles.py).
COPY *.py ./
COPY crop_profiles.json ./

# Not root. The planner keeps no state and writes no files.
RUN useradd --system --uid 10001 --no-create-home app

ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8002
USER app
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8002"]
