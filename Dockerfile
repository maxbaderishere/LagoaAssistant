FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /bin/uv

WORKDIR /srv/lagoa

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1

# Dependencies first: this layer is rebuilt only when pyproject.toml or uv.lock change
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --no-install-project

COPY alembic.ini main.py README.md ./
COPY migrations ./migrations
COPY app ./app
RUN uv sync --locked --no-default-groups

ENV PATH="/srv/lagoa/.venv/bin:$PATH"

RUN useradd --no-create-home lagoa
USER lagoa

EXPOSE 8000

# Bring the database schema up to date, then serve. Docker kills a container 10 s after asking it to stop:
# the server ends the answers in progress before that
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn main:app --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 8"]
