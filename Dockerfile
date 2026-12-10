# Mesma versão do ambiente local (.python-version = 3.12)
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /srv/app

# ffmpeg/ffprobe: conversão e medição de áudio (etapa 03).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
# Modelos do escritório (planilha e kit): as listas de área, categoria e status vêm daqui.
COPY templates ./templates

RUN useradd --system --uid 10001 --home /srv/app appuser \
    && mkdir -p /data/media && chown appuser /data/media
USER appuser

EXPOSE 8000
# Só o Caddy pode informar o IP do cliente (X-Forwarded-For): o endereço confiável vem
# de FORWARDED_ALLOW_IPS, definido no docker-compose.yml. Nunca use "*".
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
