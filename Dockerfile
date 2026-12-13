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

# v5.7.31-v5.7.56: Core + performance
RUN python3 apply_v5731_fixes.py || echo "apply_v5731_fixes.py failed"
RUN python3 fix_sql_injection.py || echo "fix_sql_injection.py failed"
RUN python3 fix_perf_v5733.py || echo "fix_perf_v5733.py failed"
RUN python3 fix_managed_bots_schema.py || echo "fix_managed_bots_schema.py failed"
RUN python3 generate_translations.py || echo "generate_translations.py failed"
RUN python3 fix_broadcast.py || echo "fix_broadcast.py failed"
RUN python3 fix_improvements.py || echo "fix_improvements.py failed"
RUN python3 fix_admin_health_button.py || echo "fix_admin_health_button.py failed"
RUN python3 fix_complete_translations.py || echo "fix_complete_translations.py failed"
RUN python3 fix_admin_health_both_menus.py || echo "fix_admin_health_both_menus.py failed"
RUN python3 fix_health_button_arabic.py || echo "fix_health_button_arabic.py failed"
RUN python3 fix_format_mismatch.py || echo "fix_format_mismatch.py failed"
RUN python3 fix_slow_queries.py || echo "fix_slow_queries.py failed"
RUN python3 fix_ratelimiter_expand.py || echo "fix_ratelimiter_expand.py failed"
RUN python3 fix_audit_gil_freeze.py || echo "fix_audit_gil_freeze.py failed"
RUN python3 fix_cpu_v5746.py || echo "fix_cpu_v5746.py failed"
RUN python3 fix_cpu_clamp_v5746.py || echo "fix_cpu_clamp_v5746.py failed"
RUN python3 fix_cpu_balance_v5747.py || echo "fix_cpu_balance_v5747.py failed"
RUN python3 fix_ratelimiter_leak_v5748.py || echo "fix_ratelimiter_leak_v5748.py failed"
RUN python3 fix_warn_logging_v5749.py || echo "fix_warn_logging_v5749.py failed"
RUN python3 fix_violation_count_v5750.py || echo "fix_violation_count_v5750.py failed"
RUN python3 fix_version_v5751.py || echo "fix_version_v5751.py failed"
RUN python3 fix_warn_toggle_feedback.py || echo "fix_warn_toggle_feedback.py failed"
RUN python3 fix_warn_toggle_v2.py || echo "fix_warn_toggle_v2.py failed"
RUN python3 fix_warn_toggle_v3.py || echo "fix_warn_toggle_v3.py failed"
RUN python3 fix_warn_toggle_v4.py || echo "fix_warn_toggle_v4.py failed"
RUN python3 fix_batch_settings_timeout.py || echo "fix_batch_settings_timeout.py failed"

# v5.7.57-v5.7.58
RUN python3 fix_audit_semaphores_v5757.py || echo "fix_audit_semaphores_v5757.py failed"
RUN python3 fix_sec_voice_v5758.py || echo "fix_sec_voice_v5758.py failed"

# v5.7.68
RUN python3 fix_menu_reorganize_v5768.py || echo "fix_menu_reorganize_v5768.py failed"

# v5.7.69-v5.7.76
RUN python3 fix_penalty_hub_v5769.py || echo "fix_penalty_hub_v5769.py failed"
RUN python3 fix_penalty_hub_chatid.py || echo "fix_penalty_hub_chatid.py failed"
RUN python3 fix_penalty_hub_route.py || echo "fix_penalty_hub_route.py failed"
RUN python3 fix_set_duration_feedback.py || echo "fix_set_duration_feedback.py failed"
RUN python3 fix_night_mode_options.py || echo "fix_night_mode_options.py failed"
RUN python3 fix_penalty_log_v5774.py || echo "fix_penalty_log_v5774.py failed"
RUN python3 fix_default_penalty_v5775.py || echo "fix_default_penalty_v5775.py failed"
RUN python3 fix_penalty_migrate_v5776.py || echo "fix_penalty_migrate_v5776.py failed"

# v5.7.77-v5.7.81
RUN python3 fix_all_penalty_feedback.py || echo "fix_all_penalty_feedback.py failed"
RUN python3 fix_penalty_feedback_v2.py || echo "fix_penalty_feedback_v2.py failed"
RUN python3 fix_violation_strikes_buttons.py || echo "fix_violation_strikes_buttons.py failed"
RUN python3 fix_vs_indent.py || echo "fix_vs_indent.py failed"
RUN python3 fix_penalty_default_mute.py || echo "fix_penalty_default_mute.py failed"

# v5.7.82: Fix _resolve_penalty() not called — penalties never applied
RUN python3 fix_resolve_penalty_call_v5782.py || echo "fix_resolve_penalty_call_v5782.py failed"

# v5.7.83: Fill missing translation keys (10,584 keys across 16 files)
RUN python3 fix_fill_translations_v5783.py || echo "fix_fill_translations_v5783.py failed"

# v5.7.84: Sync menu structure across all languages (missing buttons)
RUN python3 fix_sync_menus_v5784.py || echo "fix_sync_menus_v5784.py failed"

# v5.7.85: Fix auto_penalty='none' in DB → override to 'mute'
RUN python3 fix_none_penalty_v5785.py || echo "fix_none_penalty_v5785.py failed"

# v9.7.33-PG-RESTORE: تفعيل الاستعادة على PostgreSQL من داخل البوت
RUN python3 fix_pg_restore_v9733.py || echo "fix_pg_restore_v9733.py failed"

# v9.7.34-PG-KEY-REPAIR: تنظيف التكرارات + إصلاح قيود PK/UNIQUE المفقودة
RUN python3 fix_pg_dup_keys_v9734.py || echo "fix_pg_dup_keys_v9734.py failed"

# v9.7.35-UPLOAD-RESTORE: النسخ المرفوعة على PostgreSQL تظهر في قائمة الاستعادة
RUN python3 fix_pg_upload_v9735.py || echo "fix_pg_upload_v9735.py failed"

# v9.7.36-BWM-ANTIEVASION: سد تجاوزات فلتر الكلمات (تطويل/مسافات-فواصل/تشكيل/ZWS/توحيد الحروف) + سطر BANNED-HIT
RUN python3 fix_bwm_antiev_v9736.py || echo "fix_bwm_antiev_v9736.py failed"

# v9.7.37-FILES-NOIMPORT: /files يقرأ الملفات فقط — بلا importlib
# (كان يستورد bot.py وكل السكربتات داخل thread فيقتل/يعلّق العملية عند أي sys.exit أو انسداد)
RUN python3 fix_files_noimport_v9737.py || echo "fix_files_noimport_v9737.py failed"

# v9.7.38-PG-POOL-HEADROOM: (1) حدّ تجمّع asyncpg بلا أرضية مفروضة —
# DB_POOL_SIZE أقل من 20 مسموح (موصى به 16 على Aiven max_connections=20)
# + حماية min<=max، (2) توحيد منطق المنطقة/الكمون في db_diagnostics
# (نفس قياس RTT كان يُوصف "مسافة جغرافية" في verdict و"لا مشكلة" في
# bottleneck)، (3) توضيح DB_POOL_SIZE مقابل PG_MAX_CONNECTIONS في
# pool_health_monitor + قراءة سقف الخادم الفعلي من pg_settings.
RUN python3 fix_pool_headroom_v9738.py || echo "fix_pool_headroom_v9738.py failed"

EXPOSE 10000

CMD ["python", "bot.py"]
