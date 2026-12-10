FROM python:3.11-slim@sha256:9534e5a8e315485d4061ed659af0fd78a284c015f9b73661b41d6bab25604534

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN python -m pip install --upgrade pip setuptools==84.1.0
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core fonts-dejavu-extra \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install -r requirements.txt
RUN python -m pip uninstall -y pip
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/*

COPY alembic.ini ./
COPY app ./app
COPY bot ./bot
COPY migrations ./migrations
COPY agents_prompts ./agents_prompts
COPY scripts ./scripts

RUN groupadd --gid 10001 brenvio \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin brenvio \
    && install -d -o 10001 -g 10001 -m 0750 /data/images

USER 10001:10001

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
