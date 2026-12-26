#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pg_restore_fix.py — استعادة النسخ الاحتياطية على PostgreSQL من داخل البوت (v1.0.0)
=============================================================================
🎯 الهدف:
    كان زر الاستعادة يرد دائماً بـ
    "⚠️ الاستعادة غير مدعومة على PostgreSQL. استخدم pgAdmin يدوياً."
    هذا الموديول يجعل الاستعادة تعمل من داخل البوت مباشرة.

🧠 المسارات الثلاثة (تُكتشف تلقائياً من توقيع الملف):
    1) ملف SQLite ‏(.db):
       استعادة data-only داخل معاملة واحدة:
         TRUNCATE … RESTART IDENTITY CASCADE
         + نسخ الصفوف بأعمدة intersection فقط (بتحويل أنواع واعٍ)
         + إصلاح sequences بـ setval(max(id))
         + تحقق أعداد الصفوف لكل جدول.
       لا تحتاج أي أداة خارجية (asyncpg مثبت مسبقاً) — وهذا هو
       المسار الأساسي لمن هاجر من SQLite إلى PostgreSQL.
    2) نسخة pg_dump نصية (backup_*.dump / *.sql / *.gz):
       psql -X -v ON_ERROR_STOP=1 -f  (postgresql-client موجود في
       Dockerfile) — وهي نفس صيغة نسخ البوت على PostgreSQL
       (pg_dump بدون -Fc = SQL نصي، لا يصلح لـ pg_restore).
    3) نسخة pg_dump بصيغة custom (PGDMP): pg_restore --clean --if-exists.

🛡️ الأمان:
    - تفريغ gz بفحص حجم (منع OOM) وحذف الملف المؤقت بعد الانتهاء.
    - مسار SQLite فاتح للقراءة فقط (mode=ro).
    - كل المسار (1) داخل معاملة واحدة: أي خطأ → التراجع الكامل
      ولا تتغير قاعدة البيانات الحالية (atomic).
    - استدعاء هذه الدالة يجري بعد إغلاق اتصالات البوت
      (انظر _do_pg_restore في handlers_callback.py).

📤 النتيجة: dict موحّد:
    ok, mode, tables(list), rows(int), verify(dict|None),
    detail(str), error(str|None)
"""

import asyncio
import gzip
import json
import logging
import os
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone, date, time as dtime
from pathlib import Path

from postgres_cli import prepare_pg_cli_auth, remove_pgpass_file

logger = logging.getLogger(__name__)

# ── توقيعات الملفات ──────────────────────────────────────────
SQLITE_MAGIC = b"SQLite format 3\x00"
GZIP_MAGIC = b"\x1f\x8b"
PGDMP_MAGIC = b"PGDMP"
_PGDMP_TEXT = b"PostgreSQL database dump"

# حد أقصى 2GB بعد التفريغ (نفس FIX-B5 في database_backup.py)
_MAX_DECOMPRESSED_BYTES = 2 * 1024 ** 3

# مهلة أدوات psql/pg_restore الخارجية
_TOOL_TIMEOUT_SECONDS = 900.0

_COPY_CHUNK = 500  # صفوف لكل executemany


async def _communicate_process(proc, timeout=_TOOL_TIMEOUT_SECONDS):
    """Kill and reap external PostgreSQL tools on timeout or cancellation."""
    communicate_task = asyncio.create_task(proc.communicate())
    try:
        return await asyncio.wait_for(
            asyncio.shield(communicate_task), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if proc.returncode is None:
            proc.kill()
        try:
            await communicate_task
        except Exception:
            await proc.wait()
        raise


# ── أدوات عامة ─────────────────────────────────────────────
def _dsn() -> str:
    """DSN موحّد: نفس DATABASE_URL الذي يستخدمه اتصال البوت."""
    try:
        from database import DATABASE_URL as _url
        if _url:
            return _url
    except Exception:
        pass
    return os.getenv("DATABASE_URL", "").strip().strip('"')


def _qi(name: str) -> str:
    """quoting معرّف SQL (اسم جدول/عمود) بأمان."""
    return '"' + str(name).replace('"', '""') + '"'


def _is_valid_ident(name: str) -> bool:
    """تحقق أن المُعرّف آمن (أحرف/أرقام/شرطة سفلية فقط) قبل استخدامه في SQL."""
    if not name or not isinstance(name, str):
        return False
    import re as _re
    return bool(_re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", name))


def _find_tool(base_name: str):
    """نفس منطق _find_pg_tool: psql / pg_restore بإصدارات متعددة."""
    for candidate in (base_name,
                      f"{base_name}-18", f"{base_name}-17",
                      f"{base_name}-16", f"{base_name}-15",
                      f"{base_name}-14", f"{base_name}-13",
                      f"{base_name}-12"):
        try:
            path = shutil.which(candidate)
        except Exception:
            path = None
        if path:
            return path
    return None


def _err(error: str, mode: str = "unknown") -> dict:
    logger.error(f"❌ pg_restore_fix [{mode}]: {error}")
    return {"ok": False, "mode": mode, "tables": [], "rows": 0,
            "verify": None, "detail": "", "error": str(error)[:500]}


# ── تحويل القيم حسب نوع عمود PostgreSQL ────────────────────
def _parse_dt(value):
    """parse ISO-like 'YYYY-MM-DD[ T]HH:MM[:SS[.ffffff]]['Z'|±HH:MM]'"""
    if isinstance(value, datetime):
        return value
    s = str(value).strip()
    if not s:
        return None
    s = s.replace("T", " ")
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    naive = None
    tz = None
    # فصل الإزاحة الزمنية إن وجدت
    if "+" in s[10:]:
        idx = s.index("+", 10)
        s, off = s[:idx], s[idx:]
        tz = _parse_offset(off)
    elif s[10:].find("-") >= 0 and s[11] != "-":
        idx = s.index("-", 10)
        s, off = s[:idx], s[idx:]
        tz = _parse_offset(off)
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            naive = datetime.strptime(s, fmt)
            break
        except ValueError:
            continue
    if naive is None:
        raise ValueError(f"صيغة تاريخ غير مفهومة: {value!r}")
    return naive.replace(tzinfo=tz) if tz else naive


def _parse_offset(off: str):
    try:
        sign = -1 if off[0] == "-" else 1
        rest = off[1:]
        if ":" in rest:
            hh, mm = rest.split(":", 1)
        else:
            hh, mm = rest[:2], rest[2:] or "0"
        from datetime import timedelta
        return timezone(sign * timedelta(hours=int(hh),
                                          minutes=int(mm or 0)))
    except Exception:
        return None


def _make_converter(pg_type: str):
    """يُرجِع مُحوِّل قيمة SQLite → قيمة صالحة لعمود PostgreSQL."""
    t = (pg_type or "").lower()

    if t == "boolean":
        def conv(v):
            if v is None or v == "":
                return None
            if isinstance(v, bool):
                return v
            if isinstance(v, (int, float)):
                return v != 0
            s = str(v).strip().lower()
            return s in ("t", "true", "y", "yes", "1", "on")
        return conv

    if t == "bytea":
        def conv(v):
            if v is None:
                return None
            if isinstance(v, (bytes, bytearray, memoryview)):
                return bytes(v)
            if v == "":
                return None
            return str(v).encode("utf-8", "surrogateescape")
        return conv

    if t in ("timestamp with time zone", "timestamptz"):
        def conv(v):
            if v is None or v == "" or v == "None":
                return None
            if isinstance(v, datetime):
                return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
            if isinstance(v, (int, float)):
                return datetime.fromtimestamp(v, tz=timezone.utc)
            dt = _parse_dt(v)
            if dt is None:
                return None
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        return conv

    if t in ("timestamp without time zone", "timestamp"):
        def conv(v):
            if v is None or v == "" or v == "None":
                return None
            if isinstance(v, datetime):
                return v.replace(tzinfo=None)
            if isinstance(v, (int, float)):
                return datetime.fromtimestamp(v).replace(tzinfo=None)
            dt = _parse_dt(v)
            return None if dt is None else dt.replace(tzinfo=None)
        return conv

    if t == "date":
        def conv(v):
            if v is None or v == "":
                return None
            if isinstance(v, datetime):
                return v.date()
            if isinstance(v, date):
                return v
            return date.fromisoformat(str(v)[:10])
        return conv

    if t in ("time without time zone", "time", "time with time zone",
              "timetz"):
        def conv(v):
            if v is None or v == "":
                return None
            if isinstance(v, dtime):
                return v
            s = str(v)
            try:
                return dtime.fromisoformat(s)
            except ValueError:
                return dtime.fromisoformat(s[:8])
        return conv

    if t in ("json", "jsonb"):
        def conv(v):
            if v is None:
                return None
            if isinstance(v, (bytes, bytearray)):
                return bytes(v).decode("utf-8", "replace")
            if isinstance(v, (dict, list)):
                return json.dumps(v, ensure_ascii=False)
            return str(v)
        return conv

    if t in ("smallint", "integer", "bigint", "int2", "int4", "int8"):
        def conv(v):
            if v is None or v == "":
                return None
            return int(v)
        return conv

    if t in ("numeric", "decimal"):
        def conv(v):
            if v is None or v == "":
                return None
            try:
                return int(v)
            except (TypeError, ValueError):
                return float(v)
        return conv

    if t in ("real", "double precision", "float4", "float8"):
        def conv(v):
            if v is None or v == "":
                return None
            return float(v)
        return conv

    if t == "uuid":
        def conv(v):
            if v is None or v == "":
                return None
            if isinstance(v, (bytes, bytearray)):
                return bytes(v).decode("utf-8", "replace")
            return str(v)
        return conv

    # نص/غير ذلك — تحويل نصي متسامح
    def conv(v):
        if v is None:
            return None
        if isinstance(v, (bytes, bytearray)):
            return bytes(v).decode("utf-8", "replace")
        if isinstance(v, (dict, list)):
            return json.dumps(v, ensure_ascii=False)
        if v == "" and t not in ("text", "character varying", "character",
                                 "varchar", "char", "citext"):
            # عمود غير نصي بقيمة فارغة → NULL بدل فشل الإدراج
            return None
        return v
    return conv


# ── تفريغ gzip (بفحص حجم + حذف مؤقت) ──────────────────────
def _gunzip(gz_path: Path):
    """Decompress gzip with a hard limit on actual expanded bytes."""
    fd, tmp_name = tempfile.mkstemp(prefix="restore_", suffix=".bin")
    os.close(fd)
    tmp_path = Path(tmp_name)
    total = 0
    try:
        with gzip.open(gz_path, "rb") as f_in, open(tmp_path, "wb") as f_out:
            while True:
                chunk = f_in.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_DECOMPRESSED_BYTES:
                    raise ValueError(
                        "ملف gzip يتجاوز الحد الأقصى بعد فك الضغط "
                        f"({_MAX_DECOMPRESSED_BYTES} bytes)")
                f_out.write(chunk)
        return tmp_path
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("تعذر حذف ملف gzip المؤقت بعد فشل التفريغ: %s",
                           tmp_path)
        raise


def _read_head(path: Path, n: int = 512) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)


# ── 🆕 v9.7.34-DEDUP: مفاتيح dedupe + تنظيف الصفوف المكررة ─────────
_TAB = chr(9)                     # فاصل الحقول في صيغة COPY النصية
_NL = chr(10)                     # سطر جديد
_NULLMARK = chr(92) + "N"         # NULL في صيغة COPY النصية
_ENDMARK = chr(92) + "."           # نهاية COPY block


class _RestoreConflictError(ValueError):
    """A backup has conflicting rows for a target PRIMARY KEY/UNIQUE key."""



def _key_specs() -> dict:
    """Return {table: [(constraint_kind, columns), ...]} from PG schema specs."""
    try:
        from database_tables import PG_KEY_CONSTRAINTS
        specs = {}
        for table, kind, cols in PG_KEY_CONSTRAINTS:
            specs.setdefault(table, []).append((str(kind), list(cols)))
        return specs
    except Exception:
        return {
            "group_security": [("PRIMARY KEY", ["chat_id"])],
            "auto_reply_settings": [("PRIMARY KEY", ["chat_id"])],
            "chat_locks": [("PRIMARY KEY", ["chat_id"])],
            "group_rules": [("PRIMARY KEY", ["chat_id"])],
            "bot_groups": [("PRIMARY KEY", ["chat_id"])],
            "banned_words": [
                ("PRIMARY KEY", ["id"]),
                ("UNIQUE", ["word", "chat_id"]),
            ],
            "auto_replies": [("PRIMARY KEY", ["chat_id", "keyword"])],
            "user_groups_link": [("PRIMARY KEY", ["user_id", "chat_id"])],
            "group_admins": [("PRIMARY KEY", ["chat_id", "user_id"])],
            "user_warnings": [("PRIMARY KEY", ["user_id", "chat_id"])],
            "user_violations": [("PRIMARY KEY", ["user_id", "chat_id"])],
            "violation_penalties": [
                ("PRIMARY KEY", ["chat_id", "violation_type"])
            ],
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


def _dedupe_rows(rows, colnames, spec_list, table_name="<unknown>"):
    """Remove only identical duplicate rows for each target key.

    NULL UNIQUE keys are preserved; NULL PRIMARY KEY values abort restore.
    Conflicting rows sharing a non-NULL key raise _RestoreConflictError.
    Returns (kept rows, removed identical copies)."""
    kept = rows
    removed = 0
    for spec in spec_list:
        if (
            isinstance(spec, tuple) and len(spec) == 2
            and spec[0] in ("PRIMARY KEY", "UNIQUE")
        ):
            kind, cols = spec
        else:
            kind, cols = "UNIQUE", spec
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
                if kind == "PRIMARY KEY":
                    raise _RestoreConflictError(
                        "NULL value found in PRIMARY KEY columns "
                        f"({', '.join(cols)}) in table {table_name}; "
                        "refusing to discard data"
                    )
                out.append(row)
                continue
            k = tuple(key)
            if k in seen:
                previous = out[seen[k]]
                if previous != row:
                    raise _RestoreConflictError(
                        "conflicting rows in table "
                        f"{table_name} share a non-null unique key "
                        f"({', '.join(cols)}); refusing to discard data"
                    )
                out[seen[k]] = None
                removed += 1
            seen[k] = len(out)
            out.append(row)
        kept = [r for r in out if r is not None]
    return kept, removed


def _dedupe_plain_sql_file(src: Path, dst: Path) -> int:
    """Clean COPY blocks without silently discarding conflicting data.

    Identical duplicate copies may be removed; conflicting duplicate keys
    raise _RestoreConflictError. Other SQL lines pass through unchanged.
    """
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
                    rows, colnames, spec_list, table_name=table)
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


# ═════════════════════════════════════════════════════════
# 1) استعادة ملف SQLite داخل PostgreSQL (data-only)
# ═════════════════════════════════════════════════════════
async def _restore_sqlite(sqlite_path: Path, dsn: str) -> dict:
    import asyncpg

    def _load_sqlite():
        con = sqlite3.connect(
            f"file:{sqlite_path}?mode=ro", uri=True, timeout=5)
        try:
            tables = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            data = {}
            for t in tables:
                if not _is_valid_ident(t):
                    continue  # 🆕 تخطي أسماء الجداول غير الآمنة
                cols = [r[1] for r in con.execute(
                    "PRAGMA table_info(" + _qi(t) + ")")]
                cols = [c for c in cols if _is_valid_ident(c)]
                if not cols:
                    continue
                rows = [tuple(r) for r in con.execute(
                    "SELECT " + ", ".join(_qi(c) for c in cols) +
                    " FROM " + _qi(t))]
                data[t] = (cols, rows)
            return data
        finally:
            con.close()

    data = await asyncio.to_thread(_load_sqlite)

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
            [list(r) for r in _rows], list(_cols_sql), _spec_list,
            table_name=_t)
        if _removed:
            data[_t] = (_cols_sql, [tuple(r) for r in _kept])
            dedup_removed += _removed

    conn = None
    try:
        conn = await asyncpg.connect(
            dsn,
            server_settings={
                "application_name": "relax_pg_restore",
                "synchronous_commit": "off",
                "statement_timeout": "0",
            },
        )

        # جداول وأعمدة PostgreSQL الحالية
        pg_tables = {r["table_name"] for r in await conn.fetch(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = current_schema() "
            "AND table_type = 'BASE TABLE'")}
        pg_cols = {}
        for t in pg_tables:
            rows = await conn.fetch(
                "SELECT column_name, data_type "
                "FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = $1 "
                "ORDER BY ordinal_position", t)
            pg_cols[t] = {r["column_name"]: r["data_type"] for r in rows}

        common = [t for t in data if t in pg_tables]
        skipped = [t for t in data if t not in pg_tables]

        if not common:
            return _err(
                "لا توجد جداول مشتركة بين النسخة ومخطط PostgreSQL الحالي",
                mode="sqlite")

        copied = {}
        async with conn.transaction():
            if common:
                # أبقِ قيم sequences الحالية؛ setval أدناه يرفعها إلى
                # أقصى ID مستورد دون إعادة ضبطها إلى 1 عند فشل التحديث.
                await conn.execute(
                    "TRUNCATE TABLE " +
                    ", ".join(_qi(t) for t in common))
            for t in common:
                cols_sql, rows = data[t]
                pgcols = pg_cols[t]
                use_cols = [c for c in cols_sql
                            if c in pgcols and _is_valid_ident(c)]
                if not use_cols:
                    copied[t] = 0
                    continue
                convs = [_make_converter(pgcols[c]) for c in use_cols]
                sql = ("INSERT INTO " + _qi(t) + " ("
                       + ", ".join(_qi(c) for c in use_cols) + ") VALUES ("
                       + ", ".join("$" + str(i + 1) for i in range(len(use_cols)))
                       + ")")
                n = 0
                for i in range(0, len(rows), _COPY_CHUNK):
                    chunk = rows[i:i + _COPY_CHUNK]
                    payload = [
                        tuple(c(v) for c, v in zip(convs, row))
                        for row in chunk]
                    try:
                        await conn.executemany(sql, payload)
                    except Exception as e:
                        raise RuntimeError(
                            f"جدول {_qi(t)} "
                            f"({', '.join(use_cols)}): {e}") from e
                    n += len(chunk)
                copied[t] = n

            # تحقق داخل المعاملة قبل COMMIT؛ أي اختلاف يعيد كل التغييرات.
            verify = {}
            for t in common:
                pg_n = await conn.fetchval(
                    "SELECT COUNT(*) FROM " + _qi(t))
                sq_n = len(data[t][1])
                verify[t] = (sq_n, pg_n)
            mismatches = [t for t, (expected, actual) in verify.items()
                          if expected != actual]
            if mismatches:
                raise RuntimeError(
                    "فشل تحقق أعداد الصفوف؛ أُلغيت الاستعادة: " +
                    ", ".join(
                        f"{t} {verify[t][0]}≠{verify[t][1]}"
                        for t in mismatches))

            # إصلاح sequences: setval(max(pk)) لكل جدول
            for t in common:
                try:
                    pk_cols = [r["column_name"] for r in await conn.fetch(
                        "SELECT kcu.column_name "
                        "FROM information_schema.table_constraints tc "
                        "JOIN information_schema.key_column_usage kcu "
                        "  ON kcu.constraint_name = tc.constraint_name "
                        " AND kcu.table_schema = tc.table_schema "
                        "AND kcu.table_name = tc.table_name "
                        "WHERE tc.constraint_type = 'PRIMARY KEY' "
                        "AND tc.table_schema = current_schema() "
                        "AND tc.table_name = $1", t)]
                    for col in pk_cols:
                        if not _is_valid_ident(col):
                            continue
                        dtype = (pg_cols.get(t) or {}).get(col, "")
                        if "int" not in dtype and dtype != "smallint":
                            continue
                        seq = await conn.fetchval(
                            "SELECT pg_get_serial_sequence($1, $2)",
                            _qi(t), col)
                        if not seq:
                            continue
                        mx = await conn.fetchval(
                            "SELECT MAX(" + _qi(col) + ") FROM " + _qi(t))
                        if mx is not None:
                            # PostgreSQL sequence changes are NOT rolled
                            # back with the surrounding transaction. Never
                            # move a sequence backwards: if a later step fails,
                            # the restored rows roll back but a lowered
                            # sequence would remain behind the old live rows.
                            await conn.execute(
                                "SELECT setval("
                                "$1, GREATEST("
                                "COALESCE(pg_sequence_last_value($1::regclass), 1), "
                                "$2), true)",
                                seq, int(mx))
                except Exception as e:
                    # A successful restore must never leave a serial/identity
                    # sequence behind imported IDs. Raising inside the
                    # transaction rolls back TRUNCATE and every inserted row.
                    raise RuntimeError(
                        f"فشل تحديث sequence للجدول {t}؛ أُلغيت الاستعادة: {e}"
                    ) from e

        parts = []
        if dedup_removed:
            parts.append(
                f"🧹 صفوف مكررة حُذفت من النسخة: {dedup_removed}")
        parts.append(f"🗂️ الجداول: {len(common)}"
                      + (f" (متخطاة: {len(skipped)})" if skipped else ""))
        parts.append(f"📊 الصفوف: {sum(copied.values())}")
        parts.append("✅ تطابق أعداد الصفوف في كل الجداول")
        return {"ok": True, "mode": "sqlite",
                "tables": common, "rows": sum(copied.values()),
                "verify": verify,
                "detail": "\n".join(parts), "error": None}
    finally:
        if conn is not None:
            try:
                await conn.close()
            except Exception:
                pass


# ═════════════════════════════════════════════════════════
# 2) نسخة pg_dump نصية → psql -f
# ═════════════════════════════════════════════════════════
async def _restore_plain_sql(sql_path: Path, dsn: str, env=None) -> dict:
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
    except _RestoreConflictError as e:
        if tmp_dedup is not None:
            try:
                tmp_dedup.unlink()
            except Exception:
                pass
        return _err(
            "تم إيقاف الاستعادة لحماية البيانات: " + str(e),
            mode="plain_sql",
        )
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
           "--single-transaction", "-f", str(target)]
    try:
        # Keep cleanup around process creation too: create_subprocess_exec can
        # fail before a process exists, and every exit path must remove the
        # deduplicated temporary SQL file.
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=env)
        try:
            _, stderr = await _communicate_process(proc)
        except asyncio.TimeoutError:
            return _err("انتهت مهلة psql", mode="plain_sql")
        ok = proc.returncode == 0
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
    finally:
        if tmp_dedup is not None:
            try:
                tmp_dedup.unlink(missing_ok=True)
            except OSError:
                logger.warning("تعذر تنظيف ملف SQL المؤقت: %s", tmp_dedup)


# ═════════════════════════════════════════════════════════
# 3) نسخة pg_dump بصيغة custom (PGDMP) → pg_restore
# ═════════════════════════════════════════════════════════
async def _restore_custom_dump(dump_path: Path, dsn: str, env=None) -> dict:
    pg_restore = _find_tool("pg_restore")
    if not pg_restore:
        return _err("pg_restore غير موجود — ثبّت postgresql-client",
                    mode="custom_dump")
    cmd = [pg_restore, "--single-transaction", "--clean",
           "--if-exists", "--no-owner", "--no-privileges",
           "--dbname", dsn, str(dump_path)]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env=env)
    try:
        _, stderr = await _communicate_process(proc)
    except asyncio.TimeoutError:
        return _err("انتهت مهلة pg_restore", mode="custom_dump")
    except asyncio.CancelledError:
        raise
    if proc.returncode != 0:
        return _err((stderr or b"").decode(errors="replace")[-400:],
                    mode="custom_dump")
    return {"ok": True, "mode": "custom_dump", "tables": [],
            "rows": 0, "verify": None,
            "detail": "📦 استعادة نسخة pg_dump (custom) عبر pg_restore — نجحت.",
            "error": None}


# ═════════════════════════════════════════════════════════
# نقطة الدخول الموحّدة
# ═════════════════════════════════════════════════════════
async def restore_backup_to_postgres(backup_path) -> dict:
    """يكتشف نوع النسخة ويستعيدها إلى PostgreSQL.

    تُستدعى بعد إغلاق اتصالات البوت (DB.close) — لا تفتح شيئاً
    من كائن DB نفسه بل اتصال asyncpg مستقل قصير العمر.
    """
    try:
        path = Path(backup_path)
        if not path.exists():
            return _err(f"الملف غير موجود: {path}")
        dsn = _dsn()
        if not dsn:
            return _err("DATABASE_URL غير مضبوط")

        head = await asyncio.to_thread(_read_head, path)

        # gzip؟ → فك ثم إعادة الكشف
        tmp_dec = None
        try:
            if head.startswith(GZIP_MAGIC):
                tmp_dec = await asyncio.to_thread(_gunzip, path)
                path = tmp_dec
                head = await asyncio.to_thread(_read_head, path)

            if head.startswith(SQLITE_MAGIC):
                return await _restore_sqlite(path, dsn)

            if head.startswith(PGDMP_MAGIC):
                safe_dsn, child_env, pgpass_path = prepare_pg_cli_auth(dsn)
                try:
                    return await _restore_custom_dump(
                        path, safe_dsn, child_env)
                finally:
                    remove_pgpass_file(pgpass_path)

            # 🆕 v9.7.35-DETECT: توسيع كشف SQL النصي — بجانب توقيع
            # pg_dump (--) نقبل ملفات تبدأ بـ PRAGMA / BEGIN / CREATE /
            # INSERT (مثل مخرجات sqlite3 .dump) — كانت تُرفض خطأً
            # بـ "صيغة نسخة غير معروفة".
            if (_PGDMP_TEXT in head
                    or head.lstrip().startswith(b"--")
                    or head.lstrip().startswith(b"PRAGMA")
                    or head.lstrip().startswith(b"BEGIN")
                    or head.lstrip().startswith(b"CREATE")
                    or head.lstrip().startswith(b"INSERT")):
                safe_dsn, child_env, pgpass_path = prepare_pg_cli_auth(dsn)
                try:
                    return await _restore_plain_sql(
                        path, safe_dsn, child_env)
                finally:
                    remove_pgpass_file(pgpass_path)

            return _err("صيغة نسخة غير معروفة "
                        "(وليست SQLite / pg_dump)", mode="detect")
        finally:
            if tmp_dec is not None:
                try:
                    await asyncio.to_thread(tmp_dec.unlink)
                except Exception:
                    pass
    except Exception as e:
        logger.error(f"❌ restore_backup_to_postgres: {e}",
                     exc_info=True)
        return _err(e, mode="outer")
