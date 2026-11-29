# syntax=docker/dockerfile:1

# ---- build: compile wheels for the app and its dependencies ----
FROM python:3.12-slim AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip wheel --no-cache-dir --wheel-dir /wheels ".[postgres,server]"

# ---- runtime: small image, no build tools, non-root user ----
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
RUN useradd --create-home --uid 10001 ledgerline
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir /wheels/* && rm -rf /wheels

USER ledgerline
EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(urllib.request.urlopen('http://localhost:8000/ready', timeout=2).status != 200)"]

CMD ["uvicorn", "ledgerline.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
