FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
COPY requirements-inference.txt .
RUN pip install --no-cache-dir -r requirements-inference.txt
COPY scripts/fetch_model.py /tmp/fetch_model.py
ENV GENIE_GGUF=/opt/models/smollm2.gguf
RUN python /tmp/fetch_model.py /opt/models/smollm2.gguf
COPY . .
ENV PORT=8000
CMD ["sh","-c","exec uvicorn twiggy.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
