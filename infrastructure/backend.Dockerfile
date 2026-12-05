FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS dependencies
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.9.18@sha256:5713fa8217f92b80223bc83aac7db36ec80a84437dbc0d04bbc659cae030d8c9 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./

FROM dependencies AS test
RUN uv sync --locked
COPY alembic.ini ./
COPY backend ./backend
COPY demo ./demo
COPY tests ./tests
ENV PATH="/app/.venv/bin:$PATH"

FROM dependencies AS production
RUN uv sync --locked --no-dev && useradd --system --uid 10001 --create-home app
COPY alembic.ini ./
COPY backend ./backend
COPY demo ./demo
ENV PATH="/app/.venv/bin:$PATH"
USER app
