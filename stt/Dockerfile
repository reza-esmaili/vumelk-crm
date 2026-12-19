# CPU image. For an NVIDIA GPU use: FROM nvidia/cuda:12.4.1-cudnn-runtime-ubuntu22.04
# (install python3-pip there) and run with --gpus all; STT_DEVICE=auto picks the GPU.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 HF_HOME=/models STT_MODEL=Nimruz/Nava-ct2
ARG HF_ENDPOINT=https://huggingface.co
ENV HF_ENDPOINT=$HF_ENDPOINT
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Bake the model into the image so the server never needs internet at runtime.
# HF_ENDPOINT can point to a mirror if huggingface.co is not reachable during the build.
RUN python -c "from huggingface_hub import snapshot_download as s; s('Nimruz/Nava-ct2')"
COPY app.py .
ENV HF_HUB_OFFLINE=1
EXPOSE 8008
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8008/health')"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8008", "--workers", "1"]
