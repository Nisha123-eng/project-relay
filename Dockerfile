# Runtime image for the Relay CLI and worker. The database and Ollama are
# separate services; this image intentionally does not bundle a model.
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Project metadata and package first, so dependency layers stay cached.
COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install .

# Runtime assets used by the CLI.
COPY alembic.ini ./
COPY migrations ./migrations
COPY data ./data
COPY scripts ./scripts

# Drop to a non-root user; the schema owner performs migrations, and the app
# role is used at runtime. Both are created by the bootstrap command.
RUN useradd --create-home --uid 10001 relay
USER relay

ENTRYPOINT ["relay"]
CMD ["--help"]
