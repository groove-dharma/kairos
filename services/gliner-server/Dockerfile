FROM python:3.12-slim

WORKDIR /app

# CPU torch first from its own index (much smaller image), then the author's package.
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch

# protobuf + tiktoken: the DeBERTa-v3 tokenizer needs one of the two paths to load.
RUN pip install --no-cache-dir gliner fastapi uvicorn protobuf tiktoken

COPY . .

EXPOSE 8090
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8090"]