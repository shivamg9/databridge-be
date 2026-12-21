# databridge-be: the API (gunicorn). Runs as a non-root user (uid 10001). No secrets in the image: every secret
# comes from the environment at run time (.dockerignore keeps .env files out of the build context).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN useradd --system --uid 10001 --home /app app \
 && chown -R app /app \
 && chmod +x /app/docker/entrypoint.sh /app/docker/release.sh
USER 10001

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=6s --start-period=60s --retries=3 CMD ["python", "/app/docker/healthcheck.py"]
ENTRYPOINT ["/app/docker/entrypoint.sh"]
