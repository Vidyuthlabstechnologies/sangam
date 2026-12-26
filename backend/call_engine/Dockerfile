# Built from this folder (gcloud run deploy --source backend/call_engine, or
# docker build backend/call_engine). The app runs as the call_engine package.
FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONUNBUFFERED=1
COPY requirements.txt /srv/call_engine/requirements.txt
RUN pip install --no-cache-dir -r /srv/call_engine/requirements.txt
COPY . /srv/call_engine
# Cloud Run sets PORT; 8080 locally.
CMD ["sh", "-c", "exec uvicorn call_engine.server:app --host 0.0.0.0 --port ${PORT:-8080}"]
