# Minimal ACS Generic Webhook receiver (daily CSV).
# Base: UBI Minimal 10. Add only what the app needs.
# If `roxctl image check` fails, bump pins / package versions here and rebuild.

FROM registry.access.redhat.com/ubi10/ubi-minimal:latest

RUN microdnf -y update \
    && microdnf -y install python3 python3-pip \
    && microdnf clean all \
    && python3 -m pip install --upgrade --no-cache-dir pip

WORKDIR /app

COPY requirements.txt .
RUN python3 -m pip install --no-cache-dir -r requirements.txt

COPY webhook_core ./webhook_core
COPY daily_csv.py .

ENV HOST=0.0.0.0 \
    PORT=8080 \
    CSV_OUT_DIR=/data/reports

RUN mkdir -p /data/reports \
    && chown -R 1001:0 /app /data \
    && chmod -R g=u /app /data

USER 1001
EXPOSE 8080

# Auth via WEBHOOK_USERNAME / WEBHOOK_PASSWORD (required unless --allow-insecure).
CMD ["python3", "daily_csv.py"]
