FROM python:3.12-slim-bookworm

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

# All fix_*.py scripts have been merged into the core source code.
# The patches (v5.7.31 → v9.7.37) are now permanently baked into the
# committed .py files, so no build-time fix scripts are needed anymore.

# v9.7.38-PG-POOL-HEADROOM: (1) حدّ تجمّع asyncpg بلا أرضية مفروضة —
# DB_POOL_SIZE أقل من 20 مسموح (موصى به 16 على Aiven max_connections=20)
# + حماية min<=max، (2) توحيد منطق المنطقة/الكمون في db_diagnostics
# (نفس قياس RTT كان يُوصف "مسافة جغرافية" في verdict و"لا مشكلة" في
# bottleneck)، (3) توضيح DB_POOL_SIZE مقابل PG_MAX_CONNECTIONS في
# pool_health_monitor + قراءة سقف الخادم الفعلي من pg_settings.
RUN python3 fix_pool_headroom_v9738.py || echo "fix_pool_headroom_v9738.py failed"

# v9.7.40 TRIAL-20D: التجربة المجانية 20 يوماً بدلاً من 30 + رسالة تفعيل
# بلا ذكر المدة (locales/ar.json + نصوص fallback في المعالجين) + خطة
# "تجربة" الافتراضية 20 يوماً للتثبيتات الجديدة + توافق فحص /db_errors
# مع المدة القديمة والجديدة. السكربت idempotent — يُطبَّق عند build time.
RUN python3 fix_trial_20days_v9740.py || echo "fix_trial_20days_v9740.py failed"

EXPOSE 10000

CMD ["python", "bot.py"]
