FROM python:3.13-slim AS inference-build
RUN apt-get update && apt-get install -y --no-install-recommends build-essential cmake ninja-build && rm -rf /var/lib/apt/lists/*
ENV CMAKE_ARGS="-DGGML_NATIVE=OFF -DGGML_AVX=OFF -DGGML_AVX2=OFF -DGGML_FMA=OFF -DGGML_F16C=OFF" CMAKE_BUILD_PARALLEL_LEVEL=2
RUN pip wheel --wheel-dir /wheels --no-deps --no-binary=llama-cpp-python llama-cpp-python==0.3.19

FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
COPY --from=inference-build /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl
COPY scripts/fetch_model.py /tmp/fetch_model.py
ENV GENIE_GGUF=/opt/models/smollm2.gguf
RUN python /tmp/fetch_model.py /opt/models/smollm2.gguf
COPY . .
RUN python -c "import os; from twiggy.inference import infer; assert infer(os.environ['GENIE_GGUF'],'lunch','Choose lunch.',['rice','dosa'])[1]['completion_tokens'] == 1"
ENV PORT=8000
CMD ["sh","-c","exec uvicorn twiggy.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
