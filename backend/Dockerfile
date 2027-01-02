FROM python:3.15-slim AS builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.15-slim

WORKDIR /app

# ffmpeg turns phone recordings (m4a, opus, mp3) into WAV for voice cloning.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev ffmpeg && \
    rm -rf /var/lib/apt/lists/*

COPY --from=builder /install /usr/local

COPY . .

# The app only reads its own files, so it does not need to own them.
RUN useradd --system --uid 10001 --create-home app
USER app

EXPOSE 8000

# Behind a load balancer, set FORWARDED_ALLOW_IPS to the balancer's address
# range (or "*" on a private network) so rate limits key on the real client IP
# from X-Forwarded-For, not the balancer. WEB_CONCURRENCY sets worker count.
ENV FORWARDED_ALLOW_IPS=127.0.0.1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
