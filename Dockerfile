# syntax=docker/dockerfile:1.7
# One image, three roles (command override): api (default), worker, migrate.
#   api:     uvicorn app.main:app ...            (default CMD)
#   worker:  python -m app.worker
#   migrate: python -m app.migrate
# Build context = evalplane/ (needs engine/, api/, db/migrations/).

FROM python:3.11-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /build
# Dependencies first so code changes do not invalidate the layer cache.
COPY api/requirements.txt api/requirements.txt
RUN pip install -r api/requirements.txt
COPY engine engine
# [azure] brings azure-identity for keyless (managed identity) Azure OpenAI auth.
RUN pip install "./engine[azure]"

FROM python:3.11-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    EVALPLANE_ENV=prod
# Apply Debian security updates the base image has not picked up yet (Trivy gates on fixable HIGH/CRITICAL).
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
RUN groupadd --gid 10001 evalplane \
 && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin evalplane
COPY --from=builder /opt/venv /opt/venv
# Build tooling is not needed at runtime; setuptools/wheel vendor packages with known CVEs.
# Remove from both the venv and the base image's system Python (PATH points `python` at the venv).
RUN (/opt/venv/bin/python -m pip uninstall -y setuptools wheel || true) \
 && (/usr/local/bin/python -m pip uninstall -y setuptools wheel || true)
WORKDIR /srv
COPY --chown=10001:10001 api/app app
COPY --chown=10001:10001 db/migrations db/migrations
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=4).status == 200 else 1)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
