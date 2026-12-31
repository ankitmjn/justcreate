FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8040 \
    DATA_DIR=/persist/workspace APP_BACKUP_DIR=/persist/backups \
    ENQUIRY_AI_PROVIDER=haiku APP_HEALTHCHECK_HOST=healthcheck.railway.app \
    PRIVATE_SERVICE_HOSTS=ocr.railway.internal INVOICE_OCR_URL=http://ocr.railway.internal:8050
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home replylane
COPY replylane ./replylane
COPY scripts/pilot_maintenance.py scripts/vps_backup.py ./scripts/
COPY deploy/railway/entrypoint.py ./entrypoint.py
# A new platform volume may be root owned. Only initialization runs as root;
# the gateway and all worker threads run as uid 10001 after exec.
USER root
EXPOSE 8040
ENTRYPOINT ["python", "/app/entrypoint.py"]
CMD ["python", "-m", "replylane"]
