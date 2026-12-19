# CRM ویوملک: web, queue worker and scheduled jobs all run from this image.
# BASE_IMAGE can name a registry mirror, e.g. docker.arvancloud.ir/python:3.12-slim
ARG BASE_IMAGE=python:3.12-slim
FROM ${BASE_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN python -m venv /venv
COPY requirements.txt /tmp/requirements.txt
RUN /venv/bin/pip install --index-url "$PIP_INDEX_URL" -r /tmp/requirements.txt

FROM ${BASE_IMAGE}
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH=/venv/bin:$PATH \
    DJANGO_MEDIA_ROOT=/data/media DJANGO_PRIVATE_ROOT=/data/private
# No apt packages: the wheels bring their own libraries and tzdata comes from pip.
RUN useradd --uid 1000 --create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data/media /data/private && chown -R app:app /data
COPY --from=build /venv /venv
WORKDIR /app
COPY --chown=app:app . .
RUN sed -i 's/\r$//' docker/*.sh && chmod +x docker/*.sh
# Static files are collected at build time; the values below exist only for this step.
RUN DJANGO_DEBUG=0 DJANGO_SECRET_KEY=collectstatic REDIS_URL=redis://localhost VUMELK_MODE=live \
    python manage.py collectstatic --noinput -v 0 && chown -R app:app /app/staticfiles
USER app
EXPOSE 8001
ENTRYPOINT ["/app/docker/entrypoint.sh"]
CMD ["web"]
