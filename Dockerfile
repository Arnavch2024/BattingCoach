FROM python:3.10-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DEBIAN_FRONTEND=noninteractive \
    PORT=7860

# Install system dependencies for OpenCV and MediaPipe
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libgl1 \
    libglib2.0-0 \
    libgomp1 \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Set up standard non-root user (required by Hugging Face Spaces)
RUN useradd -m -u 1000 user
USER user
ENV HOME=/home/user \
    PATH=/home/user/.local/bin:$PATH

WORKDIR /app

# Install lightweight CPU-only PyTorch & torchvision (slashes image size from ~4.5GB down to ~1GB)
RUN pip install --no-cache-dir --user torch torchvision --extra-index-url https://download.pytorch.org/whl/cpu

# Install remaining Python dependencies
COPY --chown=user requirements.txt .
RUN pip install --no-cache-dir --user --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.txt

# Copy backend code and biomechanics analysis engine
COPY --chown=user coach_backend.py biomechanics.py auth.py ws_guard.py admin_auth.py monitoring.py ./

EXPOSE 7860 8888

# Start FastAPI Uvicorn server (dynamically binds to $PORT or default 7860)
CMD ["sh", "-c", "uvicorn coach_backend:app --host 0.0.0.0 --port ${PORT:-7860} --ws-max-size 1048576"]
