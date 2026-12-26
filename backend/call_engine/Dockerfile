# Build context is backend/, not this folder, so the image can carry the
# sibling package agent_brain/ too:
#   docker build -f call_engine/Dockerfile -t sangam-call-engine .   (from backend/)
# deploy/cloudrun/deploy-call-engine.ps1 does the same through Cloud Build
# (call_engine/cloudbuild.yaml). backend/.dockerignore and backend/.gcloudignore
# keep secrets, databases and tests out. The app runs as the call_engine package
# next to agent_brain under /srv.
FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONUNBUFFERED=1
COPY call_engine/requirements.txt /srv/call_engine/requirements.txt
RUN pip install --no-cache-dir -r /srv/call_engine/requirements.txt
# agent_brain must exist (the deploy script checks for agent_brain/__init__.py).
COPY agent_brain /srv/agent_brain
COPY call_engine /srv/call_engine
# Cloud Run sets PORT; 8080 locally.
CMD ["sh", "-c", "exec uvicorn call_engine.server:app --host 0.0.0.0 --port ${PORT:-8080}"]
