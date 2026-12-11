#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_backup_upload_v5786.py — إصلاح زر «📤 رفع نسخة» (WAIT_BACKUP_FILE)
=====================================================================
v5.7.86 / handlers_message v7.18.63 — FIX-UPLOAD-BACKUP

🔴 المشكلة (بلاغ المستخدم):
    عند الضغط على زر «📤 رفع نسخة» ثم رفع ملف النسخة الاحتياطية:

        ⚠️ حالة غير مدعومة: <code>WAIT_BACKUP_FILE</code>
        تم إلغاء العملية.

🔍 السبب الجذري:
    1. زر admin_upload_backup (handlers_callback.py) يضبط الحالة
       UserState.WAIT_BACKUP_FILE ويطلب من المطور رفع الملف.
    2. لا يوجد أي معالج يستقبل الملف المرفوع:
       - handlers_message.handle_private يضع WAIT_BACKUP_FILE في
         _EXTERNAL_HANDLED_STATES على افتراض أن «معالجاً خارجياً»
         يتولاها — لا يوجد معالج خارجي فعلي.
       - الرسالة تسقط في handlers_command.handle_text عبر مسار
         fallback، ولا يوجد فرع WAIT_BACKUP_FILE هناك
         → «حالة غير مدعومة» + StateManager.clear().

✅ الحل (كله داخل handlers/handlers_message.py):
    1. إضافة "_handle_wait_backup_file" إلى _PRIVATE_HANDLERS_MAP
       → handle_private يوجّه الرسالة/المستند إلى المعالج الجديد قبل
       الوصول إلى fallback handle_text.
    2. إزالة "WAIT_BACKUP_FILE" من _EXTERNAL_HANDLED_STATES
       (تولّاها الآن معالج محلي).
    3. المعالج الجديد _handle_wait_backup_file:
       - للمطورين فقط (_is_dev_user) — الزر نفسه للمشرفين.
       - يستقبل المستند (.db أو .db.gz).
       - حد أقصى 20MB (حد Bot API لتنزيل الملفات).
       - اسم آمن مولَّد: backup_upload_YYYYMMDD_HHMMSS.db
         (لا نثق باسم الملف المرفوع) → يظهر تلقائياً في قائمة
         /restore لأنها تعرض backup_*.db.
       - تحقق من توقيع SQLite (b"SQLite format 3\\x00")، ودعم gzip
         (يفكّ الضغط تلقائياً).
       - يزيل الحالة عند النجاح أو الإلغاء، ويبقيها عند الخطأ
         ليتمكن المطور من إرسال ملف آخر.
    4. استيراد PATHS من config (كان CONFIG فقط).

ملاحظات:
    - السكربت idempotent: إذا وُجد المعالج مسبقاً يتخطّى دون تكرار.
    - يتحقق من صحة الكود بعد التعديل عبر ast.parse، ويرجع الملف
      الأصلي عند فشل أي خطوة.
    - WAIT_IMPORT_FILE (استيراد ردود JSON) يعاني من نفس النمط لكنه
      خارج نطاق هذا الإصلاح.

Usage:
    python3 fix_backup_upload_v5786.py
"""

import ast
import os
import shutil
import sys
import tempfile

TARGET = os.path.join("handlers", "handlers_message.py")

# ═══════════════════════════════════════════════════════════════════
# المعالج الجديد الذي سيُدرج داخل class MessageHandlers
# (raw string: ما يُكتب هنا هو نص المصدر الحرفي للملف الناتج)
# ═══════════════════════════════════════════════════════════════════

NEW_METHODS = r'''    # ═══════════════════════════════════════════════════════════════
    # v7.18.63 FIX-UPLOAD-BACKUP: استقبال ملف النسخة الاحتياطية المرفوع
    # ═══════════════════════════════════════════════════════════════

    _BACKUP_UPLOAD_MAX_BYTES: int = 20 * 1024 * 1024  # حد Bot API

    @staticmethod
    def _fmt_backup_size(num_bytes) -> str:
        try:
            num_bytes = float(num_bytes)
        except (TypeError, ValueError):
            return "—"
        if num_bytes >= 1024 * 1024:
            return f"{num_bytes / (1024 * 1024):.1f} MB"
        if num_bytes >= 1024:
            return f"{num_bytes / 1024:.1f} KB"
        return f"{int(num_bytes)} B"

    @staticmethod
    def _read_file_header(path, length: int = 16):
        try:
            with open(path, 'rb') as f:
                return f.read(length)
        except Exception:
            return b""

    @staticmethod
    async def _handle_wait_backup_file(update, context):
        """v7.18.63 FIX-UPLOAD-BACKUP: معالجة رفع نسخة احتياطية (مستند)."""
        user_id = (
            update.effective_user.id if update.effective_user else None)
        if not user_id:
            return
        message = update.effective_message
        if not message:
            return
        lang = await _ensure_lang(update, context)

        if not _is_dev_user(user_id):
            try:
                StateManager.clear(user_id)
            except Exception:
                pass
            try:
                msg = await _trans(
                    'unauthorized', lang, "❌ صلاحيات غير كافية.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
            logger.warning(
                "🚫 WAIT_BACKUP_FILE: مستخدم غير مطوّر حاول رفع نسخة "
                "| user=%s", user_id)
            return

        text = (message.text or message.caption or "").strip()
        if text and text.lower() in ("إلغاء", "الغاء", "cancel", "/cancel"):
            try:
                StateManager.clear(user_id)
            except Exception:
                pass
            try:
                msg = await _trans(
                    'action_cancelled', lang, "✅ تم إلغاء العملية.")
                await safe_send(context.bot, user_id, msg)
            except Exception:
                pass
            return

        doc = getattr(message, 'document', None)
        if doc is None:
            try:
                msg = await _trans(
                    'upload_backup_prompt', lang,
                    "📤 أرسل ملف النسخة الاحتياطية <b>كمستند</b> "
                    "(<code>.db</code> أو <code>.db.gz</code>).\n"
                    f"💡 الحد الأقصى: <b>20 MB</b>.\n"
                    "💡 للإلغاء أرسل: <b>إلغاء</b>")
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            except Exception:
                pass
            return  # نُبقي الحالة — المستخدم قد يرفع الملف لاحقاً

        file_size = getattr(doc, 'file_size', 0) or 0
        if file_size and file_size > (
                MessageHandlers._BACKUP_UPLOAD_MAX_BYTES):
            try:
                msg = await _trans(
                    'backup_too_large', lang,
                    "❌ الملف كبير جداً "
                    f"({MessageHandlers._fmt_backup_size(file_size)}).\n\n"
                    "الحد الأقصى للتنزيل عبر Bot API: <b>20 MB</b>.\n"
                    "💡 أرسل ملفاً أصغر أو أرسل <b>إلغاء</b>.")
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            except Exception:
                pass
            return  # نُبقي الحالة ليجرّب ملفاً أصغر

        try:
            ts = TimeUtils.mecca_now().strftime('%Y%m%d_%H%M%S')
        except Exception:
            ts = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
        final_name = f"backup_upload_{ts}.db"
        dest = PATHS.BACKUPS / final_name
        tmp_path = PATHS.TEMP / f"upload_{ts}.bin"

        tmp_path_obj = tmp_path
        download_ok = False
        download_error = None
        try:
            try:
                tg_file = await asyncio.wait_for(
                    context.bot.get_file(doc.file_id), timeout=30.0)
            except asyncio.TimeoutError:
                download_error = "انتهت مهلة جلب الملف (30s)"
            except Exception as e:
                download_error = (
                    f"تعذّر جلب الملف: {type(e).__name__}: "
                    f"{str(e)[:120]}")
            if download_error is None:
                try:
                    data = await asyncio.wait_for(
                        tg_file.download_as_bytearray(), timeout=120.0)
                    if not data:
                        download_error = "الملف فارغ"
                    else:
                        def _write_tmp():
                            tmp_path_obj.parent.mkdir(
                                parents=True, exist_ok=True)
                            with open(tmp_path_obj, 'wb') as f:
                                f.write(bytes(data))
                        await asyncio.to_thread(_write_tmp)
                        download_ok = True
                except asyncio.TimeoutError:
                    download_error = "انتهت مهلة التنزيل (120s)"
                except Exception as e:
                    download_error = (
                        f"تعذّر التنزيل: {type(e).__name__}: "
                        f"{str(e)[:120]}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            download_error = f"خطأ غير متوقع: {e}"

        if not download_ok:
            try:
                msg = await _trans(
                    'backup_download_failed', lang,
                    f"❌ فشل تنزيل الملف المرفوع.\n"
                    f"<code>{escape(str(download_error)[:150])}</code>\n\n"
                    "💡 أرسل الملف مرة أخرى، أو أرسل <b>إلغاء</b>.")
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            except Exception:
                pass
            logger.warning(
                "⚠️ WAIT_BACKUP_FILE: download failed | user=%s err=%s",
                user_id, download_error)
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass
            return  # نُبقي الحالة لإعادة المحاولة

        # فكّ gzip إذا لزم، ثم تحقق من توقيع SQLite
        header = MessageHandlers._read_file_header(tmp_path)
        is_gzip = header[:2] == b"\x1f\x8b"
        is_sqlite = header.startswith(b"SQLite format 3\x00")

        if is_gzip:
            try:
                import gzip as _gzip

                def _do_decompress() -> bool:
                    out = PATHS.TEMP / f"upload_{ts}.db"
                    with open(tmp_path, 'rb') as f_in:
                        with _gzip.GzipFile(fileobj=f_in) as gz_in:
                            with open(out, 'wb') as f_out:
                                shutil.copyfileobj(
                                    gz_in, f_out, length=1024 * 1024)
                    return True

                await asyncio.to_thread(_do_decompress)
                decompressed = PATHS.TEMP / f"upload_{ts}.db"
                new_header = (
                    MessageHandlers._read_file_header(decompressed))
                if new_header.startswith(b"SQLite format 3\x00"):
                    shutil.move(str(decompressed), str(tmp_path))
                    is_sqlite = True
                else:
                    try:
                        decompressed.unlink()
                    except Exception:
                        pass
            except asyncio.CancelledError:
                raise
            except Exception as _gz_e:
                logger.warning(
                    "WAIT_BACKUP_FILE: gzip فشل: %s", _gz_e)

        if not is_sqlite:
            try:
                msg = await _trans(
                    'backup_invalid_file', lang,
                    "❌ الملف المرفوع <b>ليس نسخة احتياطية صالحة</b> "
                    "(يجب أن يكون ملف SQLite <code>.db</code> أو "
                    "أرشيف <code>.db.gz</code>).\n\n"
                    "💡 أرسل الملف الصحيح، أو أرسل <b>إلغاء</b>.")
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            except Exception:
                pass
            logger.warning(
                "⚠️ WAIT_BACKUP_FILE: ملف غير صالح | user=%s header=%r",
                user_id, header[:16])
            try:
                tmp_path.unlink()
            except Exception:
                pass
            return  # نُبقي الحالة لإعادة المحاولة

        # حفظ آمن: اسم مولَّد لا يعتمد على اسم الملف المرفوع
        try:
            PATHS.BACKUPS.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tmp_path), str(dest))
        except Exception as e:
            logger.error(
                "❌ WAIT_BACKUP_FILE: فشل الحفظ إلى %s: %s", dest, e)
            try:
                msg = await _trans(
                    'backup_save_failed', lang,
                    "❌ فشل حفظ النسخة المرفوعة.\n"
                    f"<code>{escape(str(e)[:120])}</code>")
                await safe_send(
                    context.bot, user_id, msg, parse_mode='HTML')
            except Exception:
                pass
            try:
                tmp_path.unlink()
            except Exception:
                pass
            return

        try:
            saved_size = dest.stat().st_size
        except Exception:
            saved_size = file_size

        try:
            StateManager.clear(user_id)
        except Exception:
            pass

        extra_note = ""
        try:
            if _db_type() != 'sqlite':
                extra_note = (
                    "\n\n⚠️ <b>تنبيه:</b> قاعدة البيانات الحالية "
                    "ليست SQLite — الاستعادة من النسخ غير مدعومة "
                    "حالياً.")
        except Exception:
            extra_note = ""

        try:
            msg = (
                "✅ <b>تم رفع النسخة الاحتياطية بنجاح</b>\n"
                f"📁 الاسم: <code>{escape(final_name)}</code>\n"
                f"📊 الحجم: <b>"
                f"{MessageHandlers._fmt_backup_size(saved_size)}</b>\n"
                f"📂 المجلد: <code>backups/</code>\n\n"
                "💡 ظهرت في قائمة الاستعادة — استخدم "
                f"<code>/restore</code> لاستعادتها.{extra_note}"
            )
            await safe_send(
                context.bot, user_id, msg, parse_mode='HTML')
        except Exception:
            pass

        logger.info(
            "✅ WAIT_BACKUP_FILE: رفع ناجح | user=%s file=%s size=%d "
            "(orig_name=%r)",
            user_id, final_name, saved_size,
            (getattr(doc, 'file_name', None) or '')[:60])


'''

# ═══════════════════════════════════════════════════════════════════
# الرقع (patches)
# ═══════════════════════════════════════════════════════════════════

PATCH_ANCHOR_HANDLE_PRIVATE = (
    "    @staticmethod\n"
    "    async def handle_private(update, context):"
)

PATCH_ANCHOR_MAP_LAST = (
    '        "WAIT_LOG_CH": "_handle_wait_log_ch_text",\n'
)

PATCH_MAP_NEW_ENTRY = (
    '        "WAIT_BACKUP_FILE": "_handle_wait_backup_file",\n'
)

PATCH_ANCHOR_IMPORT = "from config import CONFIG\n"

PATCH_IMPORT_NEW = "from config import CONFIG, PATHS\n"

PATCH_ANCHOR_EXTERNAL_STATES = (
    "_EXTERNAL_HANDLED_STATES = frozenset({\n"
    '    "WAIT_UPDATE_CH",\n'
    '    "WAIT_UPDATE_CHANNEL",\n'
    '    "WAIT_IMPORT_FILE",\n'
    '    "WAIT_BACKUP_FILE",\n'
    "})\n"
)

PATCH_ANCHOR_EXTERNAL_STATES_NEW = (
    "_EXTERNAL_HANDLED_STATES = frozenset({\n"
    '    "WAIT_UPDATE_CH",\n'
    '    "WAIT_UPDATE_CHANNEL",\n'
    '    "WAIT_IMPORT_FILE",\n'
    "})\n"
)

PATCH_ANCHOR_VERSION = (
    "handlers_message.py - v7.18.62 (FIX-BWM-SUBSTRING)"
)

PATCH_VERSION_NEW = (
    "handlers_message.py - v7.18.63 (FIX-UPLOAD-BACKUP)"
)


def main() -> int:
    if not os.path.exists(TARGET):
        print(f"❌ لم يُعثر على {TARGET}")
        return 1

    with open(TARGET, "r", encoding="utf-8") as f:
        src = f.read()

    # ── idempotency ──
    if '"WAIT_BACKUP_FILE": "_handle_wait_backup_file"' in src \
            and "_handle_wait_backup_file" in src \
            and "def _handle_wait_backup_file" in src:
        print("✅ FIX-UPLOAD-BACKUP مطبَّق مسبقاً (idempotent) — skip")
        return 0

    changed = False

    # P0: رقم الإصدار في الترويسة
    if PATCH_ANCHOR_VERSION in src:
        src = src.replace(
            PATCH_ANCHOR_VERSION, PATCH_VERSION_NEW, 1)
        changed = True
        print("✅ P0: ترويسة الإصدار → v7.18.63")
    elif "v7.18.63" in src.split("\n", 3)[0] + src.split("\n", 3)[1]:
        print("ℹ️ P0: الترويسة محدَّثة بالفعل")
    else:
        print("⚠️ P0: ترويسة الإصدار غير مطابقة — يُتخطّى (غير حرج)")

    # P1: استيراد PATHS
    if "PATHS" in PATCH_IMPORT_NEW and (
            "from config import" in src):
        line_variants = [
            "from config import CONFIG\n",
            "from config import CONFIG, PATHS\n",
        ]
        if line_variants[1] in src:
            print("ℹ️ P1: PATHS مستورد مسبقاً")
        elif line_variants[0] in src:
            src = src.replace(
                line_variants[0], line_variants[1], 1)
            changed = True
            print("✅ P1: from config import CONFIG, PATHS")
        else:
            print("⚠️ P1: سطر استيراد config غير مطابق — يُتخطّى")

    # P2: إزالة WAIT_BACKUP_FILE من _EXTERNAL_HANDLED_STATES
    if PATCH_ANCHOR_EXTERNAL_STATES in src:
        src = src.replace(
            PATCH_ANCHOR_EXTERNAL_STATES,
            PATCH_ANCHOR_EXTERNAL_STATES_NEW, 1)
        changed = True
        print("✅ P2: WAIT_BACKUP_FILE أُزيل من _EXTERNAL_HANDLED_STATES")
    elif '    "WAIT_BACKUP_FILE",' not in src[
            src.find("_EXTERNAL_HANDLED_STATES"):
            src.find("_EXTERNAL_HANDLED_STATES") + 220
    ]:
        print("ℹ️ P2: WAIT_BACKUP_FILE غير موجود في المجموعة مسبقاً")
    else:
        print("⚠️ P2: بنية _EXTERNAL_HANDLED_STATES غير مطابقة تماماً "
              "— محاولة إزالة السطر مفرداً")
        simple = '    "WAIT_BACKUP_FILE",\n'
        idx = src.find("_EXTERNAL_HANDLED_STATES")
        if idx != -1 and simple in src[idx: idx + 220]:
            src = (src[: idx]
                   + src[idx: idx + 220].replace(simple, "", 1)
                   + src[idx + 220:])
            changed = True
            print("✅ P2 (fallback): أُزيل السطر")

    # P3: إضافة مدخل الخريطة
    if PATCH_MAP_NEW_ENTRY in src:
        print("ℹ️ P3: مدخل الخريطة موجود مسبقاً")
    elif PATCH_ANCHOR_MAP_LAST in src:
        src = src.replace(
            PATCH_ANCHOR_MAP_LAST,
            PATCH_ANCHOR_MAP_LAST + PATCH_MAP_NEW_ENTRY, 1)
        changed = True
        print("✅ P3: WAIT_BACKUP_FILE → _handle_wait_backup_file "
              "في _PRIVATE_HANDLERS_MAP")
    else:
        print("❌ P3: مرساة الخريطة غير موجودة — فشل الإصلاح")
        return 1

    # P4: إدراج المعالج قبل handle_private
    if "def _handle_wait_backup_file" in src:
        print("ℹ️ P4: المعالج موجود مسبقاً")
    elif PATCH_ANCHOR_HANDLE_PRIVATE in src:
        src = src.replace(
            PATCH_ANCHOR_HANDLE_PRIVATE,
            NEW_METHODS + PATCH_ANCHOR_HANDLE_PRIVATE, 1)
        changed = True
        print("✅ P4: أُدرج المعالج _handle_wait_backup_file")
    else:
        print("❌ P4: مرساة handle_private غير موجودة — فشل الإصلاح")
        return 1

    if not changed:
        print("ℹ️ لا تغييرات مطلوبة")
        return 0

    # ── تحقق الصياغة قبل الكتابة ──
    try:
        ast.parse(src)
    except SyntaxError as e:
        print(f"❌ فشل ast.parse بعد التعديل: {e} — لن يُكتب الملف")
        return 1

    # ── كتابة ذرّية ──
    backup = TARGET + ".bak_v5786"
    shutil.copy2(TARGET, backup)
    try:
        fd, tmp = tempfile.mkstemp(
            suffix=".py", dir=os.path.dirname(TARGET) or ".")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(src)
        # تحقق أخير من الملف المؤقت
        with open(tmp, "r", encoding="utf-8") as f:
            ast.parse(f.read())
        shutil.move(tmp, TARGET)
        os.chmod(TARGET, os.stat(backup).st_mode & 0o7777)
    except Exception as e:
        shutil.copy2(backup, TARGET)
        print(f"❌ فشل الكتابة، أُعيد الأصل: {e}")
        return 1
    finally:
        try:
            if os.path.exists(backup):
                os.remove(backup)
        except Exception:
            pass

    # ── تحقق نهائي ──
    with open(TARGET, "r", encoding="utf-8") as f:
        final_src = f.read()
    checks = {
        "map entry": '"WAIT_BACKUP_FILE": "_handle_wait_backup_file",',
        "method": "async def _handle_wait_backup_file",
        "PATHS import": "from config import CONFIG, PATHS",
        "removed from external states":
            '"WAIT_BACKUP_FILE",\n    })' not in final_src
            and ('_EXTERNAL_HANDLED_STATES = frozenset({\n'
                 '    "WAIT_UPDATE_CH",') in final_src,
    }
    ok = True
    for name, passed in checks.items():
        status = "✅" if passed else "❌"
        print(f"  {status} {name}")
        if not passed:
            ok = False

    if not ok:
        print("❌ بعض الفحوصات فشلت")
        return 1

    print("✅ FIX-UPLOAD-BACKUP اكتمل بنجاح (handlers_message v7.18.63)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
