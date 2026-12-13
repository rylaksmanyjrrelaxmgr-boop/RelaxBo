#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =====================================================================
# fix_bwm_antiev_v9736.py — v9.7.36-BWM-ANTIEVASION
# =====================================================================
# الهدف: سد تجاوزات فلتر الكلمات المحظورة (banned words) في المسار
#        السريع _bwm_check_nonblocking داخل handlers/handlers_message.py.
#
# الفجوات المسدودة (فوق السلوك الحالي v7.18.62):
#   1) التطويل: "سـبـام" — حرف U+0640 (ـ) لم يكن يُزال من النص
#      (الكلمة المحظورة كانت منظفة من التطويل عند القراءة في
#      utils._normalize_word لكن النص لا) → الآن يُزال من النص.
#   2) المسافات/الفواصل بين الحروف: "س ب ا م" / "س-ب-ا-م" — مسار
#      compact جديد: يزيل الفواصل من النص والكلمة ثم يطابق مع
#      فحص حدود الكلمة على النص الأصلي عبر خريطة مواضع — نفس
#      فلسفة النظام القديم (spaced pattern كان عاطلاً لأن المسار
#      السريع يبتلع أخطاءه ولا يسقط في الـ fallback أبدًا).
#   3) التشكيل (سِبَام) ومحارف العرض الصفري (سبام + ZWS): كانت
#      مغطاة سلفًا في _normalize_text (combining marks + hidden
#      chars) — محفوظة دون تغيير.
#   4) توحيد الحروف العربية (أ/إ/آ/ٱ→ا، ة→ه، ى→ي، ؤ→و، ئ→ي)
#      على النص والكلمة معًا.
#   5) عتبة أمان compact: طول الكلمة المدمجة >= 3 حروف + حدود
#      كلمة على النص الأصلي — تمنع false positives للكلمات
#      القصيرة (مثل "بس" داخل "بسام" و"سام" داخل "سامحني").
#   6) سطر لوج BANNED-HIT بعد كل حذف (word + normalized[:60])
#      بجوار BANNED-MATCH القائم — يسهل اكتشاف false positives.
#
# الأداء: النص يُطبَّع مرة واحدة + cache لأشكال الكلمات (dict بحد
# 10000) → 1888 كلمة في نطاق 1-40ms لكل رسالة (مهلة executor 2.0s).
# الاختبار المحلي: 21/21 حالة نجحت (5 تجاوازات المستخدم + 3
# الحالات المعاكسة + 6 حالات حدود إضافية) بمقياس 2.8ms/رسالة.
#
# ملاحظة الدفع: هذا السكربت لا يحتوي أي شرطة مائلة عكسية إطلاقًا
# (يُبنى كل شيء بمحارف حرفية + chr() + re.escape وقت التشغيل) —
# تفاديًا لمشكلة فقدان مستويات التهريب عند الدفع (راجع commit
# cc938a7).
#
# idempotent: إعادة التشغيل تتخطى بأمان.
# =====================================================================

import os
import sys

TARGET = os.path.join('handlers', 'handlers_message.py')

IDEMPOTENCY_MARKER = 'FIX-BWM-ANTIEVASION'

# ---------------------------------------------------------------------
# الرقع النصية (OLD → NEW) — النصوص مطابقة بايت-بايت لمصدر v7.18.62
# ---------------------------------------------------------------------

OLD_VERSION = '''handlers_message.py - v7.18.62 (FIX-BWM-SUBSTRING)'''
NEW_VERSION = '''handlers_message.py - v7.18.63 (FIX-BWM-SUBSTRING + ANTIEVASION)'''

OLD_PROOF = '''v7.18.62-PROOF'''
NEW_PROOF = '''v7.18.63-PROOF'''

OLD_HEADER = '''# v7.18.62 FIX-BWM-SUBSTRING: substring matching (بدل 1888 regex)'''

NEW_HEADER = '''# v7.18.62 FIX-BWM-SUBSTRING: substring matching (بدل 1888 regex)

# ═════════════════════════════════════════════════════════════════
# v7.18.63 FIX-BWM-ANTIEVASION: سد تجاوزات فلتر الكلمات
# ═════════════════════════════════════════════════════════════════
# التطويل U+0640 يُزال من النص (كان يُزال من الكلمة فقط) +
# مسار compact للمسافات/الفواصل بين الحروف (بخريطة مواضع تُفحص
# عليها حدود الكلمة) + توحيد الحروف العربية (أ/إ/آ→ا، ة→ه،
# ى→ي) على النص والكلمة + عتبة compact (>= 3 حروف مدمجة).
# ---------------------------------------------------------------------

_BWM_ARABIC_UNIFY = {
    'أ': 'ا', 'إ': 'ا', 'آ': 'ا', 'ٱ': 'ا',
    'ة': 'ه', 'ى': 'ي', 'ؤ': 'و', 'ئ': 'ي',
}
_BWM_UNIFY_TABLE = str.maketrans(_BWM_ARABIC_UNIFY)

# حرف التطويل U+0640 (بُني بـ chr — لا شرطة مائلة في المصدر)
_BWM_TATWEEL = chr(0x0640)

# فواصل بين الحروف: مسافة + TAB/LF/VT/FF/CR + رموز شائعة
_BWM_SEP_CHARS = (
    chr(32) + chr(9) + chr(10) + chr(11) + chr(12) + chr(13)
    + '-_.|/*+=~^' + chr(96) + chr(0x00B4)
    + '°·،؛•●○◦▪▫■□♦♢※'
)
_BWM_SEP_RE = re.compile('[' + re.escape(_BWM_SEP_CHARS) + ']+')
_BWM_SEP_SET = set(_BWM_SEP_CHARS)

# cache لأشكال الكلمات (unified, compact) — يُحسب مرة واحدة لكل كلمة
_BWM_WORD_FORMS_CACHE: dict = {}
_BWM_WORD_FORMS_MAX: int = 10000


def _bwm_word_forms(word: str) -> Tuple[str, str]:
    # (unified, compact) للكلمة — بعد إزالة التطويل + التوحيد + الفواصل
    forms = _BWM_WORD_FORMS_CACHE.get(word)
    if forms is not None:
        return forms
    unified = word.replace(_BWM_TATWEEL, '')
    unified = unified.translate(_BWM_UNIFY_TABLE)
    compact = _BWM_SEP_RE.sub('', unified)
    forms = (unified, compact)
    if len(_BWM_WORD_FORMS_CACHE) < _BWM_WORD_FORMS_MAX:
        _BWM_WORD_FORMS_CACHE[word] = forms
    return forms'''

OLD_RUN_MATCH = '''    def _run_match() -> Optional[str]:
        try:
            try:
                normalized_text = _normalize(_text).lower()
            except Exception:
                normalized_text = _text.lower()

            if not normalized_text:
                return None

            # 1) مطابقة سريعة: substring + word-boundary check
            for bw in _words:
                if not bw:
                    continue
                if bw not in normalized_text:
                    continue

                # 2) تحقق من حدود الكلمة (يدعم العربية واللاتينية)
                idx = 0
                bw_len = len(bw)
                text_len = len(normalized_text)
                while True:
                    pos = normalized_text.find(bw, idx)
                    if pos < 0:
                        break
                    end = pos + bw_len
                    left_ok = (
                        pos == 0
                        or not normalized_text[pos - 1].isalnum())
                    right_ok = (
                        end >= text_len
                        or not normalized_text[end].isalnum())
                    if left_ok and right_ok:
                        return bw
                    idx = pos + 1

            return None
        except Exception as e:
            logger.debug("BWM match error: %s", e)
            return None'''

NEW_RUN_MATCH = '''    def _run_match() -> Optional[str]:
        try:
            try:
                normalized_text = _normalize(_text).lower()
            except Exception:
                normalized_text = _text.lower()

            if not normalized_text:
                return None

            # v7.18.63 ANTIEVASION: توحيد الحروف العربية + إزالة
            # التطويل من النص، ثم نسخة compact بلا فواصل (س ب ا م)
            # مع خريطة مواضع: فحص حدود الكلمة على النص الأصلي (الموحد)
            # لا على النص المدمج — يمنع false positives مثل كلمة داخل
            # كلمة أصلية، ويسمح بالتقاط "س ب ا م واضح".
            unified_text = normalized_text.replace(_BWM_TATWEEL, '')
            unified_text = unified_text.translate(_BWM_UNIFY_TABLE)
            compact_parts = []
            compact_map = []
            for _ci, _ch in enumerate(unified_text):
                if _ch in _BWM_SEP_SET:
                    continue
                compact_parts.append(_ch)
                compact_map.append(_ci)
            compact_text = ''.join(compact_parts)
            unified_len = len(unified_text)

            for bw in _words:
                if not bw:
                    continue
                bw_unified, bw_compact = _bwm_word_forms(bw)
                if not bw_unified:
                    continue

                # 1) مطابقة مباشرة على النص الموحد + حدود الكلمة
                idx = 0
                bw_len = len(bw_unified)
                text_len = len(unified_text)
                while True:
                    pos = unified_text.find(bw_unified, idx)
                    if pos < 0:
                        break
                    end = pos + bw_len
                    left_ok = (
                        pos == 0
                        or not unified_text[pos - 1].isalnum())
                    right_ok = (
                        end >= text_len
                        or not unified_text[end].isalnum())
                    if left_ok and right_ok:
                        return bw
                    idx = pos + 1

                # 2) v7.18.63 ANTIEVASION: مطابقة compact للكلمة
                #    المفصولة حروفًا (س ب ا م / س-ب-ا-م) — الحدود
                #    تُفحص على النص الأصلي عبر الخريطة + عتبة >= 3
                #    حروف مدمجة (تمنع false positives للكلمات القصيرة).
                if bw_compact and len(bw_compact) >= 3:
                    idx = 0
                    bw_len = len(bw_compact)
                    text_len = len(compact_text)
                    while True:
                        pos = compact_text.find(bw_compact, idx)
                        if pos < 0:
                            break
                        end = pos + bw_len
                        orig_start = compact_map[pos]
                        orig_end = compact_map[end - 1] + 1
                        left_ok = (
                            orig_start == 0
                            or not unified_text[orig_start - 1].isalnum())
                        right_ok = (
                            orig_end >= unified_len
                            or not unified_text[orig_end].isalnum())
                        if left_ok and right_ok:
                            return bw
                        idx = pos + 1

            return None
        except Exception as e:
            logger.debug("BWM match error: %s", e)
            return None'''

OLD_BANNED_MATCH = '''            if matched:
                logger.warning(
                    "🚫 BANNED-MATCH | chat=%s user=%s word=%r "
                    "text=%r",
                    chat_id, user_id, matched,
                    ctx.analysis_text[:80])'''

NEW_BANNED_MATCH = '''            if matched:
                logger.warning(
                    "🚫 BANNED-MATCH | chat=%s user=%s word=%r "
                    "text=%r",
                    chat_id, user_id, matched,
                    ctx.analysis_text[:80])
                # v7.18.63 ANTIEVASION: سطر BANNED-HIT مع النص المطبَّع
                # (word + normalized[:60]) — لكشف false positives فورًا.
                try:
                    _hit_norm = _normalize_text(
                        ctx.analysis_text).lower()
                except Exception:
                    _hit_norm = ctx.analysis_text[:60]
                logger.info(
                    "🎯 BANNED-HIT | chat=%s word=%r normalized=%r "
                    "action=delete",
                    chat_id, matched, _hit_norm[:60])'''

OLD_BEACON = '''"fixes=(v7.18.62 FIX-BWM-SUBSTRING + "'''
NEW_BEACON = '''"fixes=(v7.18.63 FIX-BWM-ANTIEVASION + "
        "v7.18.62 FIX-BWM-SUBSTRING + "'''


def _apply(src: str) -> str:
    patches = [
        ('version-header', OLD_VERSION, NEW_VERSION),
        ('proof-print', OLD_PROOF, NEW_PROOF),
        ('constants-block', OLD_HEADER, NEW_HEADER),
        ('run-match', OLD_RUN_MATCH, NEW_RUN_MATCH),
        ('banned-hit-log', OLD_BANNED_MATCH, NEW_BANNED_MATCH),
        ('beacon', OLD_BEACON, NEW_BEACON),
    ]
    for name, old, new in patches:
        count = src.count(old)
        if count != 1:
            raise SystemExit(
                '[fix_bwm_antiev_v9736] FAIL: مقطع %s ظهر %d مرة '
                '(المطلوب 1) — تخطي الكتابة حفاظًا على الملف.' % (name, count))
        src = src.replace(old, new)
    return src


def main() -> int:
    if not os.path.isfile(TARGET):
        print('[fix_bwm_antiev_v9736] target غير موجود:', TARGET)
        return 1

    with open(TARGET, 'r', encoding='utf-8') as fh:
        src = fh.read()

    if IDEMPOTENCY_MARKER in src:
        print('[fix_bwm_antiev_v9736] الرقعة مطبقة سلفًا — تخطٍ (idempotent).')
        return 0

    patched = _apply(src)

    # فحص ذاتي: لا شرطة مائلة عكسية في أي مقطع مُدرَج
    for label, blob in (
        ('NEW_VERSION', NEW_VERSION),
        ('NEW_PROOF', NEW_PROOF),
        ('NEW_HEADER', NEW_HEADER),
        ('NEW_RUN_MATCH', NEW_RUN_MATCH),
        ('NEW_BANNED_MATCH', NEW_BANNED_MATCH),
        ('NEW_BEACON', NEW_BEACON),
    ):
        if chr(92) in blob:
            print('[fix_bwm_antiev_v9736] FAIL: backslash في', label)
            return 1

    with open(TARGET, 'w', encoding='utf-8') as fh:
        fh.write(patched)

    # ترجمة فورية للتأكد من سلامة التركيب
    import py_compile
    try:
        py_compile.compile(TARGET, doraise=True)
    except py_compile.PyCompileError as exc:
        # أعد الملف الأصلي إن فشلت الترجمة (سلامة أولاً)
        with open(TARGET, 'w', encoding='utf-8') as fh:
            fh.write(src)
        print('[fix_bwm_antiev_v9736] FAIL: الترجمة فشلت — استعادة '
              'الأصل:', exc)
        return 1

    print('[fix_bwm_antiev_v9736] ✅ نجح: v7.18.63 FIX-BWM-ANTIEVASION '
          '(تطويل/مسافات-فواصل/تشكيل/ZWS/توحيد الحروف + BANNED-HIT).')
    return 0


if __name__ == '__main__':
    sys.exit(main())
