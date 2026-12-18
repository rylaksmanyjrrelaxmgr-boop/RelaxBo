#!/usr/bin/env bash
# =============================================================================
# pgloader_commands.sh — أوامر pgloader الجاهزة لترحيل نسخة RelaxBo
# من SQLite إلى PostgreSQL على Render
#
# الاستخدام:
#   1) صدّر بياناتك ثم نفّذ الملف:  bash pgloader_commands.sh
#   2) أو انسخ الأمر الذي تحتاجه فقط من هذا الملف
#
# ملاحظة: هذه أوامر pgloader الرسمية (https://pgloader.io)؛
# الخيار reset sequences إلزامي ليعمل auto-increment بعد الترحيل.
# =============================================================================
set -euo pipefail

# ---------------------------------------------------------------------------
# عدّل هذه القيم الثلاث فقط:
# ---------------------------------------------------------------------------
SQLITE_FILE="${SQLITE_FILE:-uploaded_20261211_194059_backup_20261203_215602.db}"
PG_TARGET="${PG_TARGET:-postgresql://USER:PASSWORD@dpg-xxxxxxxx.render.com:5432/relaxbodb}"
# مثال للقيمة الكاملة:
# PG_TARGET="postgresql://myuser:mypass@dpg-abc123.render.com:5432/relaxbodb"

# pgloader لا يحتاج sslmode= مع معظم الإصدارات الحديثة، لكن بعض بيئات
# Render تتطلبه — نضيفه احتياطاً في أوامر سطر الأوامر أدناه.

echo "== 1) الأداة المثبتة محلياً (Ubuntu/Debian): sudo apt install pgloader =="
pgloader sqlite://"$(pwd)/$SQLITE_FILE" "$PG_TARGET?sslmode=require"

# ---------------------------------------------------------------------------
# == 2) عبر Docker (بدون تثبيت) — أزل التعليق إذا فضّلته على الخيار الأول ==
# docker run --rm --network host -v "$(pwd)":/data dimitri/pgloader \
#     pgloader sqlite:///data/"$SQLITE_FILE" "$PG_TARGET?sslmode=require"
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# == 3) عبر ملف أوامر migrate.load (تحكم أدق) — أنشئه ثم:
#       cat > migrate.load <<EOF
#       LOAD DATABASE
#            FROM sqlite:///data/$SQLITE_FILE
#            INTO $PG_TARGET
#         WITH include drop, create tables, create indexes,
#              reset sequences, foreign keys
#         SET work_mem to '64MB', maintenance_work_mem to '128MB';
#       EOF
#       pgloader migrate.load
# ---------------------------------------------------------------------------

echo "== بعد الترحيل تحقق فوراً: =="
echo "   psql \"$PG_TARGET\" -c '\\dt'"
echo "   psql \"$PG_TARGET\" -c 'SELECT sequencename, last_value FROM pg_sequences;'"
echo "   وقارن أعداد الصفوف لكل جدول مع SQLite المصدر."
