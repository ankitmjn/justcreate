FROM justcreate-railway-audit:app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY replylane /app/replylane
COPY deploy/capacity /audit
ENV PYTHONPATH=/app:/audit INVOICE_OCR_URL="" ENQUIRY_AI_PROVIDER=haiku
CMD ["python", "/audit/server.py"]
