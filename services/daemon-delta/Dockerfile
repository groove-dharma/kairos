FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY storage.py es_client.py validation.py ledger.py views.py daemon_delta.py ./

ENV S3_ENDPOINT=http://minio.data.svc.cluster.local:9000 \
    S3_BUCKET=deltas \
    ES_URL=http://kairos-master.data.svc.cluster.local:9200 \
    DELTA_POLL=10 \
    PYTHONUNBUFFERED=1

CMD ["python3", "daemon_delta.py", "watch"]