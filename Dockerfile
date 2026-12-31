FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOST=0.0.0.0 PORT=8040 DATA_DIR=/app/data
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home replylane
COPY replylane ./replylane
COPY scripts/pilot_maintenance.py scripts/vps_backup.py ./scripts/
RUN mkdir /app/data /app/backups && chown -R replylane:replylane /app
USER replylane
VOLUME ["/app/data"]
EXPOSE 8040
CMD ["python", "-m", "replylane"]
