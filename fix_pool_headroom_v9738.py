#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# =====================================================================
# fix_pool_headroom_v9738.py -- v9.7.38 PG-POOL-HEADROOM
# =====================================================================
# ثلاثة إصلاحات مترابطة لتجمّع اتصالات PostgreSQL (Aiven defaultdb
# max_connections=20) — كلها idempotent و"كل شيء أو لا شيء" لكل ملف:
#
# (1) database.py -- إلغاء الأرضية المفروضة max(20, DB_POOL_SIZE)
#     التي أضافها fix_perf_v5733: كانت تسمح للتجمع وحده باستهلاك كل
#     اتصالات الخادم (20/20) فتفشل اتصالات psql/الترحيلات اليدوية.
#     الآن: DB_POOL_SIZE أقل من 20 مسموح (موصى به 16)، وDB_POOL_HEADROOM
#     (اختياري > 0) يخصم هامشاً من PG_MAX_CONNECTIONS كسقف إضافي.
#     بلا متغيرات بيئة: السلوك يبقى 20 (لا تغيير افتراضي).
#     + حماية min_size <= max_size (كان min=10 المفروض قد يتجاوز
#       max المُعدّ فيطمح create_pool).
#
# (2) db_diagnostics.py -- توحيد منطق المنطقة/الكمون الذي كان يناقض
#     نفسه: نفس القياس RTT=42ms كان يوصف في _compute_latency_verdict
#     بأنه "المشكلة في المسافة الجغرافية" بينما _infer_region_from_rtt
#     يصنف 15-50ms "نفس المنطقة (احتمال مرتفع)" و_identify_bottleneck
#     يصفّر db_tcp كلياً عند استنتاج نفس المنطقة فيقول "لا مشكلة".
#     الآن: نطاق واحد موحد (<15 مؤكد، 15-50 مرجّح، 50-150 غير حاسم،
#     >=150 قطعي) — التوصيف الجغرافي يبقى فقط عندما تكون المنطقة
#     مجهولة/عبر المناطق، وRTT المرتفع داخل منطقة واحدة يوصف
#     "ارتفاع RTT — ليس مسافة جغرافية"، والقياس لا يُصفَّر أبداً.
#
# (3) bot.py -- pool_health_monitor: توضيح المتغيرين المختلفين:
#     DB_POOL_SIZE (حدّ تجمّع asyncpg) مقابل PG_MAX_CONNECTIONS (سقف
#     الخادم). السقف الفعلي يُقرأ من pg_settings عند أول دورة ناجحة،
#     والسجلات تعرض الرقمين، وتحذير لمرة واحدة إذا كان التجمع قد
#     يستهلك سقف الخادم كاملاً (مع توصية DB_POOL_SIZE=16).
#
# السلامة (نفس مناهج v9737):
#   - idempotent: علامة FIX-POOL-HEADROOM-V9738 لكل ملف مستهدف.
#   - كل الرقع تُطبَّق في الذاكرة أولاً؛ لا كتابة إطلاقاً عند أي
#     عدم تطابق (كل نمط يجب أن يظهر مرة واحدة بالضبط).
#   - py_compile بعد الكتابة؛ عند فشل الترجمة يُستعاد الأصل فوراً.
#   - بلا env: لا تغيير في السلوك الافتراضي (السقف يبقى 20).
# =====================================================================

import os
import sys
import py_compile

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MARKER = 'FIX-POOL-HEADROOM-V9738'

# ---------------------------------------------------------------------
# (1) database.py
# ---------------------------------------------------------------------
# حالتان مدخل ممكنتان: بعد fix_perf_v5733 (أرضية مفروضة) أو الملف
# الخام من المستودع مباشرة. كلاهما يتحول لنفس النص النهائي.

_DB_INIT_FLOOR = r'''            self._max_connections = max(20, int(os.getenv("DB_POOL_SIZE", "20")))'''

_DB_INIT_RAW = r'''            self._max_connections = int(os.getenv("DB_POOL_SIZE", "20"))'''

_DB_INIT_NEW = r'''            # v9.7.38 FIX-POOL-HEADROOM-V9738: أُلغيت الأرضية المفروضة
            # max(20, ...) من fix_perf_v5733 — كانت تتيح للتجمع وحده
            # استهلاك كل اتصالات Aiven (max_connections=20) بلا هامش
            # لـ psql/الترحيلات اليدوية. الآن: DB_POOL_SIZE أقل من 20
            # مسموح (موصى به 16)، وDB_POOL_HEADROOM (اختياري) يخصم
            # هامشاً من PG_MAX_CONNECTIONS كسقف إضافي.
            _pool_sz_env = os.getenv("DB_POOL_SIZE", "20")
            self._max_connections = int(_pool_sz_env)
            try:
                _srv_max_env = int(os.getenv("PG_MAX_CONNECTIONS", "0"))
            except ValueError:
                _srv_max_env = 0
            try:
                _headroom_env = int(os.getenv("DB_POOL_HEADROOM", "0"))
            except ValueError:
                _headroom_env = 0
            if _srv_max_env > 0 and _headroom_env > 0:
                self._max_connections = min(
                    self._max_connections,
                    max(1, _srv_max_env - _headroom_env))
            if self._max_connections < 1:
                self._max_connections = 1'''

_DB_MIN_OLD = r'''                "min_size": max(10, self._min_connections),'''
_DB_MIN_NEW = r'''                "min_size": min(max(1, self._min_connections), self._max_connections),'''

_DB_LOG_OLD = r'''                    f"(min={max(10, self._min_connections)}, "'''
_DB_LOG_NEW = r'''                    f"(min={min(max(1, self._min_connections), self._max_connections)}, "'''

# ---------------------------------------------------------------------
# (2) db_diagnostics.py
# ---------------------------------------------------------------------

_DIAG_VERDICT_OLD = r'''    if tcp > 30 and warm < 50 and internal_db < 15:
        inferred_note = ""
        if cross.get("inferred_from_rtt"):
            inferred_note = f"\n   💡 الاستنتاج: {cross.get('inference_reason', '')}"
        return ("acceptable",
                f"🟡 الشبكة بين البوت و DB تُضيف ~{tcp:.0f}ms لكل "
                f"استعلام (RTT). DB داخلياً سريع جداً "
                f"(~{internal_db:.0f}ms). المشكلة في المسافة الجغرافية.{inferred_note}",
                f"مع {tcp:.0f}ms ذهاب-وإياب، كل استعلام معقّد (3-5 RTTs) "
                f"يستغرق ~{tcp*3:.0f}-{tcp*5:.0f}ms. "
                "انقل البوت وDB إلى نفس المنطقة، أو قلّل عدد الاستعلامات "
                "في المسارات الساخنة (N+1).")'''

_DIAG_VERDICT_NEW = r'''    if tcp > 30 and warm < 50 and internal_db < 15 and cross.get("cross_region") is False:
        # v9.7.38 FIX-POOL-HEADROOM-V9738: نفس المنطقة (مؤكدة أو مرجّحة من
        # RTT) -> ارتفاع RTT ليس "مسافة جغرافية". نطاقات موحّدة مع
        # _infer_region_from_rtt: <15ms مؤكد، 15-50ms مرجّح، 50-150ms
        # غير حاسم، >=150ms قطعي عبر المناطق.
        inferred_note = ""
        if cross.get("inferred_from_rtt"):
            inferred_note = f"\n   💡 الاستنتاج: {cross.get('inference_reason', '')}"
        _same_region_src = ("مرجّحة من RTT" if cross.get("inferred_from_rtt")
                            else "مؤكدة من متغيرات البيئة")
        return ("acceptable",
                f"🟡 الشبكة بين البوت و DB تُضيف ~{tcp:.0f}ms لكل "
                f"استعلام (RTT). DB داخلياً سريع جداً "
                f"(~{internal_db:.0f}ms). ارتفاع RTT مع منطقة واحدة "
                f"({_same_region_src}) — ليس مسافة جغرافية.{inferred_note}",
                f"مع {tcp:.0f}ms ذهاب-وإياب، كل استعلام معقّد (3-5 RTTs) "
                f"يستغرق ~{tcp*3:.0f}-{tcp*5:.0f}ms. "
                "قلّل عدد الاستعلامات في المسارات الساخنة (N+1)، "
                "وراجع ازدحام الشبكة (peering) إذا استمر الارتفاع.")
    if tcp > 30 and warm < 50 and internal_db < 15:
        # v9.7.38: المنطقة غير معروفة أو عبر المناطق بلا تأكيد —
        # التوصيف الجغرافي الأصلي يبقى هنا فقط.
        inferred_note = ""
        if cross.get("inferred_from_rtt"):
            inferred_note = f"\n   💡 الاستنتاج: {cross.get('inference_reason', '')}"
        return ("acceptable",
                f"🟡 الشبكة بين البوت و DB تُضيف ~{tcp:.0f}ms لكل "
                f"استعلام (RTT). DB داخلياً سريع جداً "
                f"(~{internal_db:.0f}ms). المشكلة في المسافة الجغرافية.{inferred_note}",
                f"مع {tcp:.0f}ms ذهاب-وإياب، كل استعلام معقّد (3-5 RTTs) "
                f"يستغرق ~{tcp*3:.0f}-{tcp*5:.0f}ms. "
                "انقل البوت وDB إلى نفس المنطقة، أو قلّل عدد الاستعلامات "
                "في المسارات الساخنة (N+1).")'''

_DIAG_BOTTLE_OLD = r'''    db_p = data.get("database") or {}
    cross = db_p.get("cross_region") or {}
    same_region_confirmed = (cross.get("cross_region") is False
                             and cross.get("inferred_from_rtt") is True)
    loop_p = data.get("event_loop") or {}
    in_startup = bool(loop_p.get("_startup_window", False))
    net_db = data.get("network_db") or {}
    db_tcp = float(net_db.get("tcp_ms") or 0)
    if same_region_confirmed:
        db_tcp = 0.0'''

_DIAG_BOTTLE_NEW = r'''    db_p = data.get("database") or {}
    cross = db_p.get("cross_region") or {}
    loop_p = data.get("event_loop") or {}
    in_startup = bool(loop_p.get("_startup_window", False))
    net_db = data.get("network_db") or {}
    # v9.7.38 FIX-POOL-HEADROOM-V9738: أُلغي تصفير db_tcp عند استنتاج "نفس
    # المنطقة" — كان يخفي زمناً حقيقياً (مثلاً 42ms) بينما
    # _compute_latency_verdict يصف الشبكة نفسها بأنها المشكلة،
    # وكان يعزو الفارق خطأً إلى database_internal. القياس يُحفظ
    # دائماً؛ التوصية وحدها تتغيّر حسب المنطقة (فرع network_db مع
    # cross_region=False أدناه).
    db_tcp = float(net_db.get("tcp_ms") or 0)'''

_DIAG_REC_OLD = r'''    elif top_name == "network_db" and cross.get("cross_region") is False:
        recommendations["network_db"] = (
            f"✅ <b>البوت و DB في نفس المنطقة</b>"
            f"{' (مُستنتَج من RTT)' if cross.get('inferred_from_rtt') else ''}. "
            f"RTT={tv:.0f}ms طبيعي للشبكة الداخلية.\n"
            f"💡 لتحسين أكثر: قلّل عدد الاستعلامات في المسارات الساخنة "
            f"(N+1 patterns).")'''

_DIAG_REC_NEW = r'''    elif top_name == "network_db" and cross.get("cross_region") is False:
        _same_reg_note = (' (مُستنتَج من RTT)' if cross.get('inferred_from_rtt') else '')
        if tv < _RTT_SAME_REGION_HIGH:
            _rtt_note = f"RTT={tv:.0f}ms ممتاز لنفس المنطقة."
        elif tv < _RTT_SAME_REGION_MEDIUM:
            _rtt_note = (
                f"RTT={tv:.0f}ms ضمن النطاق المرجّح لنفس المنطقة "
                f"({_RTT_SAME_REGION_HIGH:.0f}-{_RTT_SAME_REGION_MEDIUM:.0f}ms) "
                f"لكن أعلى من الأمثل (<{_RTT_SAME_REGION_HIGH:.0f}ms).")
        else:
            _rtt_note = (
                f"RTT={tv:.0f}ms أعلى من المتوقع لنفس المنطقة — "
                f"راجع ازدحام الشبكة/peering.")
        recommendations["network_db"] = (
            f"✅ <b>البوت و DB في نفس المنطقة</b>{_same_reg_note}. "
            f"{_rtt_note}\n"
            f"💡 لتحسين أكثر: قلّل عدد الاستعلامات في المسارات الساخنة "
            f"(N+1 patterns).")'''

_DIAG_VERSION_OLD = r'''VERSION = "7.3.1"'''
_DIAG_VERSION_NEW = r'''VERSION = "7.3.2"  # v9.7.38 FIX-POOL-HEADROOM-V9738: توحيد منطق المنطقة/الكمون'''

# ---------------------------------------------------------------------
# (3) bot.py -- pool_health_monitor
# ---------------------------------------------------------------------

_BOT_HEAD_OLD = r'''async def pool_health_monitor() -> None:
    try:
        _max_conn = int(os.getenv("PG_MAX_CONNECTIONS", "20"))
        if _max_conn <= 0:
            _max_conn = 20
    except (TypeError, ValueError):
        _max_conn = 20'''

_BOT_HEAD_NEW = r'''async def pool_health_monitor() -> None:
    # v9.7.38 FIX-POOL-HEADROOM-V9738: توضيح المتغيرين (كانا يُخلط بينهما):
    #   DB_POOL_SIZE       = حدّ تجمّع asyncpg داخل البوت (database.py).
    #   PG_MAX_CONNECTIONS = سقف اتصالات خادم PostgreSQL (Aiven: 20).
    # السقف الفعلي يُقرأ من pg_settings عند أول دورة ناجحة، وتبقى
    # PG_MAX_CONNECTIONS قيمة احتياطية. السجلات تعرض الرقمين معاً.
    try:
        _pool_max = int(os.getenv("DB_POOL_SIZE", "20"))
        if _pool_max <= 0:
            _pool_max = 20
    except (TypeError, ValueError):
        _pool_max = 20
    try:
        _max_conn = int(os.getenv("PG_MAX_CONNECTIONS", "20"))
        if _max_conn <= 0:
            _max_conn = 20
    except (TypeError, ValueError):
        _max_conn = 20
    _srv_max_resolved = False
    _warned_pool_vs_server = False'''

_BOT_SRV_OLD = r'''            data = await _fetch_pg_activity_cached()'''

_BOT_SRV_NEW = r'''            if not _srv_max_resolved:
                try:
                    _row = await DB.fetchone(
                        "SELECT setting::int AS v FROM pg_settings "
                        "WHERE name = 'max_connections'")
                    _d = _row if isinstance(_row, dict) else (
                        dict(_row) if _row else {})
                    _srv = int(_d.get("v") or 0)
                    if _srv > 0:
                        _max_conn = _srv
                        _srv_max_resolved = True
                except Exception:
                    pass
            data = await _fetch_pg_activity_cached()'''

_BOT_WARN_OLD = r'''            util_pct = (total / _max_conn * 100) if total else 0
            if idle_in_tx >= _PM_IDLE_TX_ERROR_THRESHOLD or util_pct >= _PM_UTIL_CRITICAL_PCT:'''

_BOT_WARN_NEW = r'''            util_pct = (total / _max_conn * 100) if total else 0
            if not _warned_pool_vs_server and _pool_max >= _max_conn:
                _warned_pool_vs_server = True
                logger.warning(
                    "⚠️ pool: DB_POOL_SIZE=%d >= سقف اتصالات الخادم %d — "
                    "التجمّع وحده قد يستهلك كل الاتصالات ولا يترك "
                    "اتصالاً لـ psql/الترحيلات. موصى به: DB_POOL_SIZE=%d.",
                    _pool_max, _max_conn, max(1, _max_conn - 4),
                )
            if idle_in_tx >= _PM_IDLE_TX_ERROR_THRESHOLD or util_pct >= _PM_UTIL_CRITICAL_PCT:'''

_BOT_LOG1_OLD = r'''                logger.error(
                    "🔴 pool CRITICAL: total=%d/%d idle_tx=%d util=%.0f%%",
                    total, _max_conn, idle_in_tx, util_pct,
                )'''
_BOT_LOG1_NEW = r'''                logger.error(
                    "🔴 pool CRITICAL: total=%d/%d (server) pool_max=%d "
                    "idle_tx=%d util=%.0f%%",
                    total, _max_conn, _pool_max, idle_in_tx, util_pct,
                )'''

_BOT_LOG2_OLD = r'''                logger.warning(
                    "⚠️ pool DIAG: total=%d/%d util=%.0f%%",
                    total, _max_conn, util_pct,
                )'''
_BOT_LOG2_NEW = r'''                logger.warning(
                    "⚠️ pool DIAG: total=%d/%d (server) pool_max=%d util=%.0f%%",
                    total, _max_conn, _pool_max, util_pct,
                )'''

_BOT_LOG3_OLD = r'''                logger.info(
                    "🟢 pool HEALTH: total=%d/%d util=%.0f%%",
                    total, _max_conn, util_pct,
                )'''
_BOT_LOG3_NEW = r'''                logger.info(
                    "🟢 pool HEALTH: total=%d/%d (server) pool_max=%d util=%.0f%%",
                    total, _max_conn, _pool_max, util_pct,
                )'''

# ---------------------------------------------------------------------
# قوائم الرقع (الاسم، النمط/الأنماط القديمة، النص الجديد)
# ---------------------------------------------------------------------

DB_PATCHES = [
    ('pool-init-max', [_DB_INIT_FLOOR, _DB_INIT_RAW], _DB_INIT_NEW),
    ('pool-min-clamp', _DB_MIN_OLD, _DB_MIN_NEW),
    ('pool-init-log', _DB_LOG_OLD, _DB_LOG_NEW),
]

DIAG_PATCHES = [
    ('verdict-region-split', _DIAG_VERDICT_OLD, _DIAG_VERDICT_NEW),
    ('bottleneck-zeroout', _DIAG_BOTTLE_OLD, _DIAG_BOTTLE_NEW),
    ('same-region-recommendation', _DIAG_REC_OLD, _DIAG_REC_NEW),
    ('version-bump', _DIAG_VERSION_OLD, _DIAG_VERSION_NEW),
]

BOT_PATCHES = [
    ('monitor-header', _BOT_HEAD_OLD, _BOT_HEAD_NEW),
    ('server-limit-from-pg-settings', _BOT_SRV_OLD, _BOT_SRV_NEW),
    ('pool-vs-server-warning', _BOT_WARN_OLD, _BOT_WARN_NEW),
    ('log-critical', _BOT_LOG1_OLD, _BOT_LOG1_NEW),
    ('log-diag', _BOT_LOG2_OLD, _BOT_LOG2_NEW),
    ('log-health', _BOT_LOG3_OLD, _BOT_LOG3_NEW),
]


def _patch_target(rel_path, patch_list):
    """تطبيق كل رقعة الملف دفعة واحدة أو لا شيء.

    يعيد (status, msg): 'applied' | 'skip' | 'fail'.
    لا تُكتب أي بايتات على القرص عند أي فشل، وعند فشل py_compile
    يُستعاد المحتوى الأصلي فوراً.
    """
    path = os.path.join(_BASE_DIR, rel_path)
    if not os.path.isfile(path):
        return 'fail', 'الملف غير موجود: %s' % rel_path
    with open(path, 'r', encoding='utf-8') as fh:
        src = fh.read()
    if MARKER in src:
        return 'skip', 'الرقعة مطبّقة سلفاً (idempotent)'

    patched = src
    for name, olds, new in patch_list:
        if isinstance(olds, str):
            olds = [olds]
        matches = [o for o in olds if patched.count(o) == 1]
        if not matches:
            counts = [patched.count(o) for o in olds]
            return 'fail', ('الرقعة %r غير موجودة (تكرارات=%s) — '
                            'الملف لم يُمَس' % (name, counts))
        if len(matches) > 1:
            return 'fail', ('الرقعة %r ملتبسة: أكثر من نمط مطابق — '
                            'الملف لم يُمَس' % name)
        patched = patched.replace(matches[0], new, 1)

    if MARKER not in patched:
        return 'fail', 'العلامة غائبة بعد الرقع — الملف لم يُمَس'

    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(patched)
    try:
        py_compile.compile(path, doraise=True)
    except py_compile.PyCompileError as exc:
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(src)
        return 'fail', 'py_compile فشل — استعادة الأصل: %s' % str(exc)[:120]
    return 'applied', 'تم التطبيق'


def main():
    print('=' * 66)
    print('  fix_pool_headroom_v9738.py -- v9.7.38 PG-POOL-HEADROOM')
    print('=' * 66)
    # bot.py now contains the complete pool-monitor implementation directly.
    # Keep the historical DB/diagnostics build patches, but do not re-patch
    # the monitor: its source implementation is already final and tested.
    targets = [
        ('database.py', DB_PATCHES),
        ('db_diagnostics.py', DIAG_PATCHES),
    ]
    results = []
    for rel_path, patches in targets:
        status, msg = _patch_target(rel_path, patches)
        results.append((rel_path, status, msg))
        icon = {'applied': 'OK  ', 'skip': 'SKIP', 'fail': 'FAIL'}[status]
        print('  [%s] %-18s %s' % (icon, rel_path, msg))
    print('=' * 66)
    failed = sum(1 for _, s, _ in results if s == 'fail')
    if failed:
        print('  WARNING: %d ملف فشل — راجع الرسائل أعلاه.' % failed)
        return 1
    print('  تمت معالجة إصلاحات v9.7.38 (pool/region) بنجاح.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
