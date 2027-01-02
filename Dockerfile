ARG PYTHON_BASE_IMAGE=python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
FROM ${PYTHON_BASE_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates gnupg \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        | gpg --dearmor -o /usr/share/keyrings/pgdg.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/pgdg.gpg] http://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update && apt-get install -y --no-install-recommends \
        postgresql-client-18 \
        libzbar0 \
        tesseract-ocr \
        tesseract-ocr-ara \
        tesseract-ocr-eng \
        tesseract-ocr-fas \
        tesseract-ocr-rus \
        ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY . .

# Historical fixes are committed in the application source.
# fix_pool_headroom_v9738.py remains a build-time patch for its separate PR;
# trial duration and activation messages are now canonical in source files.

# v9.7.38-PG-POOL-HEADROOM: (1) حدّ تجمّع asyncpg بلا أرضية مفروضة —
# DB_POOL_SIZE أقل من 20 مسموح (موصى به 16 على Aiven max_connections=20)
# + حماية min<=max، (2) توحيد منطق المنطقة/الكمون في db_diagnostics
# (نفس قياس RTT كان يُوصف "مسافة جغرافية" في verdict و"لا مشكلة" في
# bottleneck)، (3) توضيح DB_POOL_SIZE مقابل PG_MAX_CONNECTIONS في
# pool_health_monitor + قراءة سقف الخادم الفعلي من pg_settings.
RUN python3 fix_pool_headroom_v9738.py

EXPOSE 10000

CMD ["python", "bot.py"]
