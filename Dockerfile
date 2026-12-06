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

# v5.7.31-v5.7.44: Core fixes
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

# v5.7.45-v5.7.50: Performance + warning system
RUN python3 fix_audit_gil_freeze.py || echo "fix_audit_gil_freeze.py failed"
RUN python3 fix_cpu_v5746.py || echo "fix_cpu_v5746.py failed"
RUN python3 fix_cpu_clamp_v5746.py || echo "fix_cpu_clamp_v5746.py failed"
RUN python3 fix_cpu_balance_v5747.py || echo "fix_cpu_balance_v5747.py failed"
RUN python3 fix_ratelimiter_leak_v5748.py || echo "fix_ratelimiter_leak_v5748.py failed"
RUN python3 fix_warn_logging_v5749.py || echo "fix_warn_logging_v5749.py failed"
RUN python3 fix_violation_count_v5750.py || echo "fix_violation_count_v5750.py failed"

# v5.7.51: Version markers
RUN python3 fix_version_v5751.py || echo "fix_version_v5751.py failed"

# v5.7.52-v5.7.55: Warning toggle improvements
RUN python3 fix_warn_toggle_feedback.py || echo "fix_warn_toggle_feedback.py failed"
RUN python3 fix_warn_toggle_v2.py || echo "fix_warn_toggle_v2.py failed"
RUN python3 fix_warn_toggle_v3.py || echo "fix_warn_toggle_v3.py failed"
RUN python3 fix_warn_toggle_v4.py || echo "fix_warn_toggle_v4.py failed"

# v5.7.56: Fix batch settings timeout
RUN python3 fix_batch_settings_timeout.py || echo "fix_batch_settings_timeout.py failed"

# v5.7.57: Restore audit semaphore variables deleted by v5.7.48
RUN python3 fix_audit_semaphores_v5757.py || echo "fix_audit_semaphores_v5757.py failed"

# v5.7.58: Add sec_voice button to security menu in all 17 languages
RUN python3 fix_sec_voice_v5758.py || echo "fix_sec_voice_v5758.py failed"

# v5.7.59: Penalty UX — toast + stay in menu + selection marker (auto_penalty)
RUN python3 fix_penalty_ux_v5759.py || echo "fix_penalty_ux_v5759.py failed"

# v5.7.60: Unified penalty UX — toast + stay + marker for ALL 5 penalty flows
RUN python3 fix_penalty_ux_unified_v5760.py || echo "fix_penalty_ux_unified_v5760.py failed"

# v5.7.61: Final penalty UX — safety net with flexible patterns (catches anything missed)
RUN python3 fix_penalty_ux_final_v5761.py || echo "fix_penalty_ux_final_v5761.py failed"

# v5.7.62: Penalty marker — fetch current penalty from DB when OPENING menu
RUN python3 fix_penalty_marker_v5762.py || echo "fix_penalty_marker_v5762.py failed"

# v5.7.63: Duration UX — toast + stay + ✅ marker for penalty durations
RUN python3 fix_duration_ux_v5763.py || echo "fix_duration_ux_v5763.py failed"

# v5.7.64: Add logging to 827 silent except Exception: pass blocks
RUN python3 fix_silent_except_v5764.py || echo "fix_silent_except_v5764.py failed"

# v5.7.65: Fill missing translation keys (12,247 keys across 18 files)
RUN python3 fix_missing_translations_v5765.py || echo "fix_missing_translations_v5765.py failed"

# v5.7.66: Arabic translations — 167 most important keys
RUN python3 fix_ar_translations_v5766.py || echo "fix_ar_translations_v5766.py failed"

# v5.7.67: Fix penalty_type NameError — mute/ban now works after max violations
RUN python3 fix_penalty_type_v5767.py || echo "fix_penalty_type_v5767.py failed"

# v5.7.68: Reorganize security + admin_panel menus (grouped, no buttons removed)
RUN python3 fix_menu_reorganize_v5768.py || echo "fix_menu_reorganize_v5768.py failed"

# v5.7.69: Penalty hub — unified penalty menu (1 button instead of 8 scattered)
RUN python3 fix_penalty_hub_v5769.py || echo "fix_penalty_hub_v5769.py failed"

EXPOSE 10000

CMD ["python", "bot.py"]
