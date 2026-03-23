# Purchase-to-Pay API (uv)

## Setup

```bash
uv sync
```

## Run API

```bash
uv run uvicorn src.main:app --reload
```

## Run Streamlit Endpoint Playground

```bash
uv run streamlit run ui/app.py
```

Use the playground to call each API endpoint, inspect response payloads/headers, and pass a client ID header (`X-Client-ID`) for easier tracing.

## Dev Commands

```bash
uv run pytest
uv run ruff check .
uv run ruff format .
uv run mypy src
```
