# Flask API + the ingestion Lambda + local OCR. Build context is the repo root,
# so backend/, lambda/ and localstack/schema.py can all be copied in.
#
#   OCR_ENGINE=tesseract  ~350 MB, fast build (default)
#   OCR_ENGINE=easyocr    ~2 GB, more accurate on messy receipts
FROM python:3.11-slim

ARG OCR_ENGINE=tesseract
ENV OCR_ENGINE=${OCR_ENGINE} \
    EASYOCR_MODULE_PATH=/opt/easyocr \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app:/lambda:/localstack

# tesseract-ocr is the binary pytesseract wraps; libglib/libgl are OpenCV
# runtime libs EasyOCR needs; curl is handy for debugging inside the container.
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr libglib2.0-0 libgl1 curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# EasyOCR branch: CPU-only torch, plus the model weights baked in at build time
# so the running container never needs the network.
RUN if [ "$OCR_ENGINE" = "easyocr" ]; then \
        pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.4.1 torchvision==0.19.1 && \
        pip install --no-cache-dir easyocr==1.7.2 && \
        mkdir -p "$EASYOCR_MODULE_PATH/model" "$EASYOCR_MODULE_PATH/user_network" && \
        python -c "import easyocr, os; p=os.environ['EASYOCR_MODULE_PATH']; easyocr.Reader(['en'], gpu=False, verbose=False, model_storage_directory=p+'/model', user_network_directory=p+'/user_network')" ; \
    fi

COPY backend/ /app/
COPY lambda/ /lambda/
COPY localstack/schema.py /localstack/schema.py

EXPOSE 5000
# 120s timeout: the default 30s kills a worker mid-OCR on a big photo.
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--timeout", "120", "--access-logfile", "-", "app:app"]
