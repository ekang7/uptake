FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
WORKDIR /uptake/backend

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

COPY app ./app
CMD [".venv/bin/uvicorn", "app.api:app", "--host", "0.0.0.0", "--reload"]
