#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_pg_dup_keys_v9734.py — تنظيف التكرارات + إصلاح قيود المفاتيح المفقودة
========================================================================
المشكلة (v9.7.33 وما قبل):
    الاستعادة على PostgreSQL تفشل بـ:
      psql:backup_*.db:4428: ERROR: could not create unique index
      "group_security_pkey" DETAIL: Key (chat_id)=(-1003669001897)
      is duplicated.

السبب الجذري:
    قاعدة هُجّرت من SQLite إلى PostgreSQL قد تفقد قيود PRIMARY KEY/UNIQUE
    على بعض الجداول (مثل group_security) — فيتراكم أكثر من صف لكل chat_id:
      1) ملف SQLite القديم نفسه كان يحمل تكرارات (مخططه بلا قيد).
      2) INSERT OR IGNORE يُترجم إلى ON CONFLICT DO NOTHING — وبلا قيد
         لا يمنع شيئاً → صف جديد عند كل استدعاء إعدادات.
    النتيجة: نسخ pg_dump تحمل الصفوف المكررة → يفشل إنشاء
    group_security_pkey عند الاستعادة، ويتوقف psql فيبقى ما بعده من
    قيود/فهارس غير مُنشأة (قاعدة ناقصة).

الحل (v9.7.34-PG-KEY-REPAIR) على شقّين:
    1) database_tables.py:
       - PG_KEY_CONSTRAINTS: مواصفات كل قيود PK/UNIQUE المتوقعة
         (مطابقة تماماً لـ DDL create_tables_postgres — 45 جدولاً).
       - _repair_missing_key_constraints_postgres(): يُنفَّذ في كل إقلاع
         (idempotent): يكتشف القيد المفقود، يحذف الصفوف المكررة (يبقي
         الأحدث ctid)، ثم يضيف القيد. الفهارس غير الصالحة (INVALID) لنفس
         الأعمدة تُحذف ويُبنى القيد بدلها.
    2) handlers/pg_restore_fix.py (v9.7.34-DEDUP):
       - تنظيف الصفوف المكررة داخل COPY blocks لملفات pg_dump النصية
         قبل psql (نُبقي الصف الأخير لكل مفتاح) — فتعمل النسخ القديمة
         الملوثة بالتكرارات.
       - نفس التنظيف لمسار استعادة ملفات SQLite (.db) قبل النسخ.

ملاحظة تحصين: هذا الملف لا يحتوي أي شرطة مائلة عكسية إطلاقاً — كل
تسلسلات التاب/السطر الجديد/NULL في الكود المُدرَج تُبنى بـ chr() في وقت
التشغيل (نفس تحصين fix_pg_restore_v9733.py ضد فقدان مستويات التهريب).

التشغيل:  python3 fix_pg_dup_keys_v9734.py  (idempotent)
يُنفَّذ تلقائياً في Docker build (انظر سطر RUN في Dockerfile).
"""

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
TARGET_DT = BASE / "database_tables.py"
TARGET_PG = BASE / "handlers" / "pg_restore_fix.py"


def _fail(msg: str):
    print(f"❌ fix_pg_dup_keys_v9734: {msg}")
    sys.exit(1)


def _replace_once(text: str, old: str, new: str, tag: str) -> str:
    n = text.count(old)
    if n != 1:
        _fail(f"anchor '{tag}' count={n} (expected 1) — "
              f"الملف تغيّر؟ التعديل لم يُطبَّق")
    return text.replace(old, new, 1)


# ═════════════════════════════════════════════════════════════════════
# 1) database_tables.py — المواصفات + دالة الإصلاح
# ═════════════════════════════════════════════════════════════════════

A_DT_SPEC = '''
# =====================================================================
# Migrations — إضافة أعمدة مفقودة
# =====================================================================

_GROUP_SECURITY_NEW_COLUMNS = ['''

N_DT_SPEC = '''# ═════════════════════════════════════════════════════════════════════
# 🆕 v9.7.34-PG-KEY-REPAIR: مواصفات قيود المفاتيح المتوقعة + دالة الإصلاح
# =====================================================================
# السبب: قاعدة هُجّرت من SQLite قد تفقد قيود PRIMARY KEY/UNIQUE (مثل
# group_security.chat_id) فتتراكم صفوف مكررة ويفشل إنشاء group_security_pkey
# عند الاستعادة (psql: ERROR: could not create unique index "group_security_pkey"
# DETAIL: Key (chat_id)=(...) is duplicated). الإصلاح هنا يجري في كل إقلاع.
# ═════════════════════════════════════════════════════════════════════

# (table, kind, columns) — مطابقة لقائمة CREATE TABLE في
# create_tables_postgres (45 جدولاً). فهرس idx_posts_unique التعبيري
# مستثنى عمداً (تعبيرات COALESCE لا تُدار هنا).
PG_KEY_CONSTRAINTS = (
    ("schema_version", "PRIMARY KEY", ["version"]),
    ("users", "PRIMARY KEY", ["user_id"]),
    ("users", "UNIQUE", ["referral_code"]),
    ("user_channels", "PRIMARY KEY", ["id"]),
    ("user_channels", "UNIQUE", ["user_id", "channel_id"]),
    ("posts", "PRIMARY KEY", ["id"]),
    ("schedule", "PRIMARY KEY", ["channel_db_id"]),
    ("last_publish", "PRIMARY KEY", ["channel_db_id"]),
    ("bot_groups", "PRIMARY KEY", ["chat_id"]),
    ("chat_locks", "PRIMARY KEY", ["chat_id"]),
    ("user_groups_link", "PRIMARY KEY", ["user_id", "chat_id"]),
    ("group_admins", "PRIMARY KEY", ["chat_id", "user_id"]),
    ("hidden_owner_groups", "PRIMARY KEY", ["chat_id", "owner_id"]),
    ("hidden_admins", "PRIMARY KEY", ["chat_id", "admin_id"]),
    ("anonymous_admins", "PRIMARY KEY", ["chat_id", "anonymous_id"]),
    ("group_security", "PRIMARY KEY", ["chat_id"]),
    ("banned_words", "PRIMARY KEY", ["id"]),
    ("banned_words", "UNIQUE", ["word", "chat_id"]),
    ("auto_replies", "PRIMARY KEY", ["chat_id", "keyword"]),
    ("auto_reply_settings", "PRIMARY KEY", ["chat_id"]),
    ("support_tickets", "PRIMARY KEY", ["id"]),
    ("bot_admins", "PRIMARY KEY", ["user_id"]),
    ("bot_addition_log", "PRIMARY KEY", ["id"]),
    ("settings", "PRIMARY KEY", ["key"]),
    ("referrals", "PRIMARY KEY", ["id"]),
    ("referrals", "UNIQUE", ["referrer_id", "referred_id"]),
    ("referral_rewards", "PRIMARY KEY", ["user_id"]),
    ("user_reminder_settings", "PRIMARY KEY", ["user_id"]),
    ("user_translation", "PRIMARY KEY", ["user_id"]),
    ("contests", "PRIMARY KEY", ["id"]),
    ("contest_participants", "PRIMARY KEY", ["id"]),
    ("contest_participants", "UNIQUE", ["user_id", "contest_id"]),
    ("contest_winners", "PRIMARY KEY", ["id"]),
    ("admin_logs", "PRIMARY KEY", ["id"]),
    ("user_warnings", "PRIMARY KEY", ["user_id", "chat_id"]),
    ("user_violations", "PRIMARY KEY", ["user_id", "chat_id"]),
    ("group_rules", "PRIMARY KEY", ["chat_id"]),
    ("user_messages", "PRIMARY KEY", ["user_id", "chat_id"]),
    ("scheduled_posts", "PRIMARY KEY", ["id"]),
    ("sentiment_history", "PRIMARY KEY", ["id"]),
    ("plans", "PRIMARY KEY", ["id"]),
    ("plans", "UNIQUE", ["name"]),
    ("subscriptions", "PRIMARY KEY", ["id"]),
    ("invoices", "PRIMARY KEY", ["id"]),
    ("invoices", "UNIQUE", ["number"]),
    ("payment_logs", "PRIMARY KEY", ["id"]),
    ("user_penalties", "PRIMARY KEY", ["id"]),
    ("violation_penalties", "PRIMARY KEY", ["chat_id", "violation_type"]),
    ("gift_codes", "PRIMARY KEY", ["id"]),
    ("gift_codes", "UNIQUE", ["code"]),
    ("user_points", "PRIMARY KEY", ["user_id"]),
    ("penalty_archive", "PRIMARY KEY", ["id"]),
    ("auto_blocked_sources", "PRIMARY KEY", ["source_id"]),
)


async def _repair_missing_key_constraints_postgres(conn, logger) -> int:
    """🆕 v9.7.34-PG-KEY-REPAIR: إعادة بناء قيود PK/UNIQUE المفقودة.

    قواعد هُجّرت من SQLite قد تفقد قيود المفاتيح فتتراكم صفوف مكررة
    (chat_id واحد بعدة صفوف) ويفشل بناء group_security_pkey عند
    الاستعادة. يعمل في كل إقلاع (idempotent):
      1) يجلب الجداول والفهارس الحالية من pg_index.
      2) لكل قيد مفقود: يحذف الصفوف المكررة (يبقي الأحدث ctid) ثم يضيف
         القيد. فهرس UNIQUE غير صالح (INVALID) لنفس الأعمدة يُحذف أولاً.
    يعيد عدد القيود التي أُضيفت.
    """
    try:
        tables = {
            r["tablename"] for r in await conn.fetch(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = current_schema()")
        }
        if not tables:
            return 0

        idx_rows = await conn.fetch("""
            SELECT t.relname AS tbl,
                   i.indisprimary AS is_pk,
                   i.indisunique AS is_uniq,
                   i.indisvalid AS is_valid,
                   c.relname AS idx_name,
                   (SELECT string_agg(a.attname, ',' ORDER BY k.ord)
                      FROM unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord)
                      JOIN pg_attribute a
                        ON a.attrelid = t.oid AND a.attnum = k.attnum
                   ) AS cols
            FROM pg_index i
            JOIN pg_class c ON c.oid = i.indexrelid
            JOIN pg_class t ON t.oid = i.indrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            WHERE n.nspname = current_schema()
        """)
    except Exception as e:
        if logger:
            logger.warning(f"⚠️ v9.7.34 key-repair introspect: {e}")
        return 0

    existing = {}
    for r in idx_rows:
        tbl = r["tbl"]
        cols = [c.strip() for c in (r["cols"] or "").split(",") if c.strip()]
        existing.setdefault(tbl, []).append({
            "is_pk": bool(r["is_pk"]),
            "is_uniq": bool(r["is_uniq"]),
            "is_valid": bool(r["is_valid"]),
            "name": r["idx_name"],
            "cols": cols,
        })

    repaired = 0
    dups_removed = 0
    invalid_dropped = 0

    for table, kind, cols in PG_KEY_CONSTRAINTS:
        if table not in tables:
            continue
        # 🆕 FIX-SQL-INJECTION: تحقق من المُعرّفات قبل بناء SQL
        if not _is_valid_index_name(table):
            if logger:
                logger.warning(f"⚠️ v9.7.34: skip unsafe table name: {table!r}")
            continue
        if not all(_is_valid_index_name(c) for c in cols):
            if logger:
                logger.warning(f"⚠️ v9.7.34: skip unsafe cols on {table}: {cols}")
            continue
        want = set(cols)
        matches = [e for e in existing.get(table, [])
                   if set(e["cols"]) == want
                   and (e["is_pk"] if kind == "PRIMARY KEY" else e["is_uniq"])]

        if any(e["is_valid"] for e in matches):
            continue  # القيد موجود وصالح — لا شيء لنفعله

        # فهرس موجود لكنه INVALID → احذفه ثم أضف القيد الصحيح
        for e in matches:
            if not e["is_valid"]:
                try:
                    idx_n = e["name"]
                    if not _is_valid_index_name(idx_n):
                        continue
                    await conn.execute("DROP INDEX IF EXISTS " + idx_n)
                    invalid_dropped += 1
                except Exception as de:
                    if logger:
                        logger.debug(f"⚠️ drop invalid {e['name']}: {de}")

        cols_sql = ", ".join(cols)
        try:
            # 1) حذف الصفوف المكررة (نُبقي الأحدث: أكبر ctid)
            deleted = await conn.fetchval(
                ("WITH d AS ("
                 "  DELETE FROM {t} WHERE ctid IN ("
                 "    SELECT ctid FROM ("
                 "      SELECT ctid, ROW_NUMBER() OVER ("
                 "        PARTITION BY {c} ORDER BY ctid DESC) rn"
                 "      FROM {t}"
                 "    ) x WHERE rn > 1"
                 "  ) RETURNING 1"
                 ") SELECT COUNT(*) FROM d").format(t=table, c=cols_sql)
            )
            dups_removed += int(deleted or 0)

            # 2) PRIMARY KEY يرفض NULL — احذف الصفوف ذات المفتاح الفارغ
            if kind == "PRIMARY KEY":
                null_del = await conn.fetchval(
                    ("WITH d AS ("
                     "  DELETE FROM {t} WHERE {nulls}"
                     "  RETURNING 1"
                     ") SELECT COUNT(*) FROM d").format(
                        t=table,
                        nulls=" OR ".join(c + " IS NULL" for c in cols))
                )
                dups_removed += int(null_del or 0)

            # 3) أضف القيد
            if kind == "PRIMARY KEY":
                name = table + "_pkey"
                stmt = ("ALTER TABLE " + table + " ADD CONSTRAINT " + name +
                        " PRIMARY KEY (" + cols_sql + ")")
            else:
                name = table + "_" + "_".join(cols) + "_key"
                stmt = ("ALTER TABLE " + table + " ADD CONSTRAINT " + name +
                        " UNIQUE (" + cols_sql + ")")
            await conn.execute(stmt)
            repaired += 1
            if logger:
                logger.info(
                    f"🔧 v9.7.34: أُضيف القيد {name} على {table} "
                    f"(حُذف {int(deleted or 0)} صف مكرر)"
                )
        except Exception as e:
            if logger:
                logger.warning(
                    f"⚠️ v9.7.34: فشل قيد {kind} على "
                    f"{table}({cols_sql}): {e}"
                )

    if logger and (repaired or dups_removed or invalid_dropped):
        logger.info(
            f"✅ v9.7.34 key-repair: قيود أُضيفت={repaired}، "
            f"صفوف مكررة حُذفت={dups_removed}، "
            f"فهارس غير صالحة حُذفت={invalid_dropped}"
        )
    return repaired


'''

A_DT_FAST = '''
        await _ensure_auto_blocked_table_postgres(conn, logger)

        if do_heavy:'''

N_DT_FAST = '''
        await _ensure_auto_blocked_table_postgres(conn, logger)

        # 🆕 v9.7.34-PG-KEY-REPAIR: إصلاح قيود المفاتيح المفقودة (كل إقلاع)
        await _repair_missing_key_constraints_postgres(conn, logger)

        if do_heavy:'''

A_DT_FULL = '''
    await _ensure_auto_blocked_table_postgres(conn, logger)

    await _migrate_missing_columns_postgres(conn, logger)'''

N_DT_FULL = '''
    await _ensure_auto_blocked_table_postgres(conn, logger)

    # 🆕 v9.7.34-PG-KEY-REPAIR: إصلاح قيود المفاتيح المفقودة (كل إقلاع)
    await _repair_missing_key_constraints_postgres(conn, logger)

    await _migrate_missing_columns_postgres(conn, logger)'''


# ═════════════════════════════════════════════════════════════════════
# 2) handlers/pg_restore_fix.py — تنظيف التكرارات في النسخ قبل الاستعادة
# ═════════════════════════════════════════════════════════════════════

A_PG_HELP = '''
def _read_head(path: Path, n: int = 512) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)
'''

N_PG_HELP = A_PG_HELP + '''

# ── 🆕 v9.7.34-DEDUP: مفاتيح dedupe + تنظيف الصفوف المكررة ─────────
_TAB = chr(9)                     # فاصل الحقول في صيغة COPY النصية
_NL = chr(10)                     # سطر جديد
_NULLMARK = chr(92) + "N"         # NULL في صيغة COPY النصية
_ENDMARK = chr(92) + "."           # نهاية COPY block


def _key_specs() -> dict:
    """🆕 v9.7.34: {table: [[cols...], ...]} — مفاتيح كل جدول المتوقعة
    (PRIMARY KEY/UNIQUE من database_tables.PG_KEY_CONSTRAINTS)."""
    try:
        from database_tables import PG_KEY_CONSTRAINTS
        specs = {}
        for table, _kind, cols in PG_KEY_CONSTRAINTS:
            specs.setdefault(table, []).append(list(cols))
        return specs
    except Exception:
        return {
            "group_security": [["chat_id"]],
            "auto_reply_settings": [["chat_id"]],
            "chat_locks": [["chat_id"]],
            "group_rules": [["chat_id"]],
            "bot_groups": [["chat_id"]],
            "banned_words": [["word", "chat_id"]],
            "auto_replies": [["chat_id", "keyword"]],
            "user_groups_link": [["user_id", "chat_id"]],
            "group_admins": [["chat_id", "user_id"]],
            "user_warnings": [["user_id", "chat_id"]],
            "user_violations": [["user_id", "chat_id"]],
            "violation_penalties": [["chat_id", "violation_type"]],
        }


def _parse_copy_header(line: str):
    """تفكيك سطر 'COPY public.t (cols...) FROM stdin;' — بلا regex."""
    s = line.strip()
    tail = " FROM stdin;"
    if not (s.startswith("COPY ") and s.endswith(tail)):
        return None
    body = s[len("COPY "):-len(tail)].strip()
    lp = body.find(" (")
    if lp < 0:
        return None
    tbl = body[:lp].strip()
    if tbl.startswith("public."):
        tbl = tbl[len("public."):]
    colspec = body[lp + 1:].strip()
    if not (colspec.startswith("(") and colspec.endswith(")")):
        return None
    cols = [c.strip().strip('"')
            for c in colspec[1:-1].split(",")]
    return tbl, cols


def _dedupe_rows(rows, colnames, spec_list):
    """حذف الصفوف المكررة (نُبقي الأخير) لكل مفتاح في spec_list.

    صفوف NULL المفتاح لا تُعتبر مكررة (UNIQUE يسمح بتعددها).
    يعيد (الصفوف المُبقاة، عدد المحذوفات)."""
    kept = rows
    removed = 0
    for cols in spec_list:
        try:
            idxs = [colnames.index(c) for c in cols]
        except ValueError:
            continue
        seen = {}
        out = []
        for row in kept:
            key = []
            null_key = False
            for i in idxs:
                v = row[i] if i < len(row) else None
                if v is None or v == _NULLMARK:
                    null_key = True
                    break
                key.append(v)
            if null_key:
                out.append(row)
                continue
            k = tuple(key)
            if k in seen:
                out[seen[k]] = None     # الصف الأقدم يُسقط — الأخير يبقى
                removed += 1
            seen[k] = len(out)
            out.append(row)
        kept = [r for r in out if r is not None]
    return kept, removed


def _dedupe_plain_sql_file(src: Path, dst: Path) -> int:
    """🆕 v9.7.34-DEDUP: يمر على ملف pg_dump نصي وينظف COPY blocks
    للجداول ذات مفاتيح (نُبقي الصف الأخير لكل مفتاح).
    الخطوط الأخرى تُمرَّر كما هي. يعيد عدد الصفوف المحذوفة."""
    specs = _key_specs()
    removed_total = 0
    fin = open(src, "r", encoding="utf-8", errors="surrogateescape")
    fout = open(dst, "w", encoding="utf-8", errors="surrogateescape")
    try:
        table = None
        colnames = []
        spec_list = []
        rows = []
        for line in fin:
            if table is None:
                parsed = _parse_copy_header(line)
                if parsed and parsed[0] in specs:
                    table, colnames = parsed
                    spec_list = specs[table]
                    rows = []
                fout.write(line)
                continue
            stripped = line.rstrip(_NL)
            if stripped == _ENDMARK:
                kept, removed = _dedupe_rows(
                    rows, colnames, spec_list)
                removed_total += removed
                for r in kept:
                    fout.write(_TAB.join(r) + _NL)
                fout.write(line)
                table = None
                continue
            rows.append(stripped.split(_TAB))
    finally:
        try:
            fin.close()
        except Exception:
            pass
        try:
            fout.close()
        except Exception:
            pass
    return removed_total
'''

A_PG_FUNC = '''async def _restore_plain_sql(sql_path: Path, dsn: str) -> dict:
    psql = _find_tool("psql")
    if not psql:
        return _err("psql غير موجود — ثبّت postgresql-client "
                    "(موجود في Dockerfile: postgresql-client-18)",
                    mode="plain_sql")
    cmd = [psql, dsn, "-X", "-v", "ON_ERROR_STOP=1",
           "-f", str(sql_path)]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    try:
        _, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=_TOOL_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        proc.kill()
        return _err("انتهت مهلة psql", mode="plain_sql")
    if proc.returncode != 0:
        return _err((stderr or b"").decode(errors="replace")[-400:],
                    mode="plain_sql")
    return {"ok": True, "mode": "plain_sql", "tables": [],
            "rows": 0, "verify": None,
            "detail": "📄 استعادة نسخة pg_dump (SQL) عبر psql — نجحت.",
            "error": None}
'''

N_PG_FUNC = '''async def _restore_plain_sql(sql_path: Path, dsn: str) -> dict:
    psql = _find_tool("psql")
    if not psql:
        return _err("psql غير موجود — ثبّت postgresql-client "
                    "(موجود في Dockerfile: postgresql-client-18)",
                    mode="plain_sql")

    # 🆕 v9.7.34-DEDUP: تنظيف الصفوف المكررة داخل COPY blocks أولاً —
    # نسخ pg_dump لقاعدة هُجّرت من SQLite قد تحمل تكرارات
    # (group_security وغيره) فيفشل بناء group_security_pkey في psql.
    tmp_dedup = None
    target = sql_path
    removed = 0
    try:
        fd, tmp_name = tempfile.mkstemp(prefix="dedup_", suffix=".sql")
        os.close(fd)
        tmp_dedup = Path(tmp_name)
        removed = await asyncio.to_thread(
            _dedupe_plain_sql_file, sql_path, tmp_dedup)
        if removed:
            target = tmp_dedup
        else:
            try:
                tmp_dedup.unlink()
            except Exception:
                pass
            tmp_dedup = None
    except Exception as e:
        logger.warning(f"⚠️ dedupe pre-pass: {e} — psql على الملف الأصلي")
        if tmp_dedup is not None:
            try:
                tmp_dedup.unlink()
            except Exception:
                pass
        tmp_dedup = None
        removed = 0

    cmd = [psql, dsn, "-X", "-v", "ON_ERROR_STOP=1",
           "-f", str(target)]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    try:
        _, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=_TOOL_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        proc.kill()
        if tmp_dedup is not None:
            try:
                tmp_dedup.unlink()
            except Exception:
                pass
        return _err("انتهت مهلة psql", mode="plain_sql")
    ok = proc.returncode == 0
    if tmp_dedup is not None:
        try:
            tmp_dedup.unlink()
        except Exception:
            pass
    if not ok:
        return _err((stderr or b"").decode(errors="replace")[-400:],
                    mode="plain_sql")
    detail = "📄 استعادة نسخة pg_dump (SQL) عبر psql — نجحت."
    if removed:
        detail += f" — حُذف {removed} صف مكرر من النسخة قبل الاستعادة."
    return {"ok": True, "mode": "plain_sql", "tables": [],
            "rows": 0, "verify": None,
            "detail": detail,
            "error": None}
'''

A_PG_SQLITE = '''    data = await asyncio.to_thread(_load_sqlite)
    conn = None
    try:'''

N_PG_SQLITE = '''    data = await asyncio.to_thread(_load_sqlite)

    # 🆕 v9.7.34-DEDUP: حذف الصفوف المكررة حسب مفاتيح الجداول —
    # ملفات SQLite القديمة قد تحمل تكرارات (group_security وغيره)
    # تكسر PRIMARY KEY عند النسخ إلى PostgreSQL.
    dedup_removed = 0
    _specs = _key_specs()
    for _t, (_cols_sql, _rows) in list(data.items()):
        _spec_list = _specs.get(_t)
        if not _spec_list or not _rows:
            continue
        _kept, _removed = _dedupe_rows(
            [list(r) for r in _rows], list(_cols_sql), _spec_list)
        if _removed:
            data[_t] = (_cols_sql, [tuple(r) for r in _kept])
            dedup_removed += _removed

    conn = None
    try:'''

A_PG_PARTS = '''        parts = []
        parts.append(f"🗂️ الجداول: {len(common)}"'''

N_PG_PARTS = '''        parts = []
        if dedup_removed:
            parts.append(
                f"🧹 صفوف مكررة حُذفت من النسخة: {dedup_removed}")
        parts.append(f"🗂️ الجداول: {len(common)}"'''


# ═════════════════════════════════════════════════════════════════════
# التنفيذ
# ═════════════════════════════════════════════════════════════════════

def main() -> None:
    if not TARGET_DT.exists():
        _fail(f"الملف غير موجود: {TARGET_DT}")
    if not TARGET_PG.exists():
        _fail(f"الملف غير موجود: {TARGET_PG}")
    dt = TARGET_DT.read_text(encoding="utf-8")
    pg = TARGET_PG.read_text(encoding="utf-8")

    dt_done = "PG_KEY_CONSTRAINTS" in dt
    pg_done = "_dedupe_plain_sql_file" in pg
    if dt_done and pg_done:
        print("✅ fix_pg_dup_keys_v9734: مطبَّق مسبقاً (idempotent) — تخطٍ")
        return

    # ── 1) database_tables.py ──────────────────────────────────
    if not dt_done:
        dt = _replace_once(dt, A_DT_SPEC, N_DT_SPEC + A_DT_SPEC,
                           "dt-spec")
        dt = _replace_once(dt, A_DT_FAST, N_DT_FAST, "dt-fast-call")
        dt = _replace_once(dt, A_DT_FULL, N_DT_FULL, "dt-full-call")
    try:
        compile(dt, str(TARGET_DT), "exec")
    except SyntaxError as e:
        _fail(f"database_tables.py لا يترجم بعد التعديل "
              f"(SyntaxError: {e}) — لم يُكتب")

    # ── 2) handlers/pg_restore_fix.py ───────────────────────────
    if not pg_done:
        pg = _replace_once(pg, A_PG_HELP, N_PG_HELP, "pg-helpers")
        pg = _replace_once(pg, A_PG_FUNC, N_PG_FUNC, "pg-plain-sql")
        pg = _replace_once(pg, A_PG_SQLITE, N_PG_SQLITE, "pg-sqlite-dedup")
        pg = _replace_once(pg, A_PG_PARTS, N_PG_PARTS, "pg-parts")
    try:
        compile(pg, str(TARGET_PG), "exec")
    except SyntaxError as e:
        _fail(f"handlers/pg_restore_fix.py لا يترجم بعد التعديل "
              f"(SyntaxError: {e}) — لم يُكتب")

    # ── تحقق نهائي ──────────────────────────────────────────────
    for needle, tag in (("_repair_missing_key_constraints_postgres",
                         "repair-fn"),
                        ("PG_KEY_CONSTRAINTS", "spec"),
                        ("_dedupe_plain_sql_file", "dedup-fn")):
        if needle not in (dt + pg):
            _fail(f"التحقق {tag} فشل")

    TARGET_DT.write_text(dt, encoding="utf-8")
    TARGET_PG.write_text(pg, encoding="utf-8")
    print("✅ fix_pg_dup_keys_v9734: أُضيفت مواصفات PG_KEY_CONSTRAINTS "
          "(45 جدولاً) + _repair_missing_key_constraints_postgres "
          "(إقلاع كل مرة) في database_tables.py؛ "
          "وأُضيف dedupe للنسخ النصية (pg_dump) وSQLite في "
          "handlers/pg_restore_fix.py")


if __name__ == "__main__":
    main()
