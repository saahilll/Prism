FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    FASTEMBED_CACHE_PATH=/opt/fastembed

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Bake the ~90MB MiniLM ONNX model into the image; otherwise the first
# cache/routing call downloads it at runtime.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('sentence-transformers/all-MiniLM-L6-v2')"

COPY prism prism
COPY data data
COPY scripts scripts

EXPOSE 8080
CMD ["uvicorn", "prism.main:app", "--host", "0.0.0.0", "--port", "8080"]
