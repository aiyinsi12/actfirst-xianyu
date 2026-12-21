FROM python:3.12-slim-bookworm
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"
RUN pip install --no-cache-dir uv
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project
COPY ops ./ops
CMD ["uvicorn", "ops.app:app", "--host", "0.0.0.0", "--port", "18082"]
