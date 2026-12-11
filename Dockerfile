FROM python:3.11-alpine3.25@sha256:ba1173be64ff0075e656f190915238f68698a6586d20def3dcd7fd8e6c859542 AS wheel-base
RUN apk upgrade --no-cache

FROM wheel-base AS dependencies


COPY requirements.txt /tmp/requirements.txt
RUN python -m pip install --upgrade pip setuptools==84.1.0 \
    && python -m pip install --only-binary=:all: --ignore-installed --prefix=/install -r /tmp/requirements.txt
FROM python:3.11-alpine3.24@sha256:7fbad8e4652eae0186429a6f26cf5b23e27e8c6fd7ac4d0cfd7a6988cdeea1e1 AS runtime

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apk upgrade --no-cache \
    && apk add --no-cache font-dejavu \
    && mkdir -p /usr/share/fonts/truetype \
    && ln -s /usr/share/fonts/dejavu /usr/share/fonts/truetype/dejavu \
    && test -f /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf \
    && addgroup -g 10001 -S brenvio \
    && adduser -S -D -H -u 10001 -G brenvio brenvio \
    && install -d -o 10001 -g 10001 -m 0750 /data/images \
    && python -m pip uninstall -y pip setuptools \
    && rm -rf /usr/local/lib/python3.11/ensurepip
COPY --from=dependencies /install/ /usr/local/

COPY alembic.ini ./
COPY app ./app
COPY bot ./bot
COPY migrations ./migrations
COPY agents_prompts ./agents_prompts
COPY scripts ./scripts

USER 10001:10001
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
