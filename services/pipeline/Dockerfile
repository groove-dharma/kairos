FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Default entrypoint is the worker; the api deployment overrides the command.
CMD ["python", "worker.py"]