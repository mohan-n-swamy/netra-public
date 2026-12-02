# Netra review webapp — FastAPI service. Mirrors voc-control-tower's slim build.
FROM python:3.12-slim AS base
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

# deps first (layer cache)
COPY web/requirements.txt /app/web/requirements.txt
RUN pip install -r /app/web/requirements.txt

# app code (web/ package + the reasons/sampling shared with the scorer)
COPY web/ /app/web/
# netra/ is needed at RUNTIME by the review app, not just the scorer: the penalty
# write-back on /api/review/submit imports netra.penalty_client + netra.token_store.
# Without this the import fails, the fail-soft handler swallows it, and every
# confirmed violation silently returns {"status":"error"} instead of writing.
COPY netra/ /app/netra/
# QualityLead's review-v2 UI (served at /review-v2, public URL /netra/review-v2/).
COPY frontend/ /app/frontend/

EXPOSE 8011
# health: GET /healthz. Run uvicorn directly (1 worker; bump via compose if needed).
CMD ["python", "-m", "uvicorn", "web.app:app", "--host", "0.0.0.0", "--port", "8011"]
