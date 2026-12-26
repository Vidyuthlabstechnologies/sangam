# Build from backend/:  docker build -f call_engine/Dockerfile -t sangam-call-engine .
FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONUNBUFFERED=1
COPY call_engine/requirements.txt /srv/call_engine/requirements.txt
RUN pip install --no-cache-dir -r /srv/call_engine/requirements.txt
COPY call_engine /srv/call_engine
EXPOSE 8080
# One instance only in week 1: calls are kept in memory.
CMD ["uvicorn", "call_engine.server:app", "--host", "0.0.0.0", "--port", "8080"]
