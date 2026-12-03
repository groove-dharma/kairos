FROM python:3.12-slim

# CPU torch first from its own index (much smaller image), then the author's package.
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch

RUN pip install --no-cache-dir gliner fastapi uvicorn

EXPOSE 8090
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8090"]