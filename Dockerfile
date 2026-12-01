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
    && echo "deb [signed-by=/usr/share/keyrings/pgdg.gpg] \
        http://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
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

# v5.7.31: RateLimiter release + warn-parallel + penalty-msg-bg
RUN python3 apply_v5731_fixes.py || echo "apply_v5731_fixes.py failed"

# v5.7.32: SQL injection fixes
RUN python3 fix_sql_injection.py || echo "fix_sql_injection.py failed"

# v5.7.33: DB pool min=20 + RateLimiter 30 concurrent + send timeout 2s
RUN python3 fix_perf_v5733.py || echo "fix_perf_v5733.py failed"

# v5.7.34: Fix managed_bots schema
RUN python3 fix_managed_bots_schema.py || echo "fix_managed_bots_schema.py failed"

# v5.7.34: Generate translations.json
RUN python3 generate_translations.py || echo "generate_translations.py failed"

# v5.7.36: Broadcast feature
RUN python3 fix_broadcast.py || echo "fix_broadcast.py failed"

# v5.7.37: /health command + weekly perf report
RUN python3 fix_improvements.py || echo "fix_improvements.py failed"

# v5.7.38: Add Health button to admin panel (full menu)
RUN python3 fix_admin_health_button.py || echo "fix_admin_health_button.py failed"

# v5.7.39: Complete missing translations
RUN python3 fix_complete_translations.py || echo "fix_complete_translations.py failed"

# v5.7.40: Add Health button to admin short menu too
RUN python3 fix_admin_health_both_menus.py || echo "fix_admin_health_both_menus.py failed"

# v5.7.41: Arabic button text
RUN python3 fix_health_button_arabic.py || echo "fix_health_button_arabic.py failed"

# v5.7.42: Fix .format() placeholder mismatch
RUN python3 fix_format_mismatch.py || echo "fix_format_mismatch.py failed"

# v5.7.43: Fix slow queries (cache TTL + channels cache + index)
RUN python3 fix_slow_queries.py || echo "fix_slow_queries.py failed"

# v5.7.44: Expand RateLimiter (30->50 concurrent, 2s->3s timeout)
RUN python3 fix_ratelimiter_expand.py || echo "fix_ratelimiter_expand.py failed"

# v5.7.45: Fix audit GIL freeze — ProcessPoolExecutor (no more bot freeze during /audit)
RUN python3 fix_audit_gil_freeze.py || echo "fix_audit_gil_freeze.py failed"

# v5.7.46: CPU optimizations — drop detector CPU from 99% to ~55-65%
RUN python3 fix_cpu_v5746.py || echo "fix_cpu_v5746.py failed"

# v5.7.46 hotfix: clamp pool workers to 4 + async concurrency to 2
# (overrides stale Render dashboard env var DETECTOR_POOL_WORKERS=16)
RUN python3 fix_cpu_clamp_v5746.py || echo "fix_cpu_clamp_v5746.py failed"

# v5.7.47: Rebalance CPU vs detection — pool 8, throttle 95%, restore OCR 2nd pass
RUN python3 fix_cpu_balance_v5747.py || echo "fix_cpu_balance_v5747.py failed"

# v5.7.48: Fix RateLimiter semaphore leak — safe_send wrapper + lazy ProcessPool
RUN python3 fix_ratelimiter_leak_v5748.py || echo "fix_ratelimiter_leak_v5748.py failed"

# v5.7.49: Add logging to warning system — make failures visible
RUN python3 fix_warn_logging_v5749.py || echo "fix_warn_logging_v5749.py failed"

# v5.7.50: Fix violation_count NameError — root cause of warnings not working
RUN python3 fix_violation_count_v5750.py || echo "fix_violation_count_v5750.py failed"

EXPOSE 10000

CMD ["python", "bot.py"]
