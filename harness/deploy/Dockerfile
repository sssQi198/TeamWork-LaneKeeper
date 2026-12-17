# Build from the repository root:
#   docker build -f deploy/Dockerfile -t harness .
#
# The image runs `python -m harness serve`. Persist data on the /data volume.
# Do not copy secrets or a .env file into this image. Pass them at run time.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HARNESS_DATA_DIR=/data \
    HARNESS_HOST=0.0.0.0 \
    HARNESS_PORT=8000

WORKDIR /app

RUN useradd --system --uid 10001 --create-home harness \
    && mkdir -p /data \
    && chown harness:harness /data

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir .

USER harness

VOLUME ["/data"]
EXPOSE 8000

CMD ["python", "-m", "harness", "serve"]
