FROM python:3.11-slim-bookworm
WORKDIR /app
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py subtitle_ocr.py exact_detector_preprocess.py frame_ocr.py ./
ENV PYTHONUNBUFFERED=1 HF_HUB_DISABLE_XET=1
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=15m --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"
CMD ["uvicorn", "frame_ocr:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
