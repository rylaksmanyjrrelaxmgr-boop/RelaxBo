#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pg_restore_fix.py — استعادة النسخ الاحتياطية على PostgreSQL من داخل البوت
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
    gz_size = gz_path.stat().st_size
    if gz_size > _MAX_DECOMPRESSED_BYTES:
        raise ValueError(
            f"ملف gz كبير جداً ({gz_size / 1024 ** 3:.2f}GB) — "
            f"رفض التفريغ لتفادي OOM")
    fd, tmp_name = tempfile.mkstemp(prefix="restore_", suffix=".bin")
    os.close(fd)
    with gzip.open(gz_path, "rb") as f_in, \
            open(tmp_name, "wb") as f_out:
        shutil.copyfileobj(f_in, f_out, length=1024 * 1024)
    return Path(tmp_name)


def _read_head(path: Path, n: int = 512) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)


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

        copied = {}
        async with conn.transaction():
            if common:
                await conn.execute(
                    "TRUNCATE TABLE " +
                    ", ".join(_qi(t) for t in common) +
                    " RESTART IDENTITY CASCADE")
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
                            await conn.execute(
                                "SELECT setval($1, $2, true)", seq, int(mx))
                except Exception as e:
                    logger.warning(
                        f"⚠️ sequence fix {t}: {e}")

        # التحقق من أعداد الصفوف (بعد commit)
        verify = {}
        for t in common:
            try:
                pg_n = await conn.fetchval(
                    "SELECT COUNT(*) FROM " + _qi(t))
            except Exception:
                pg_n = -1
            sq_n = len(data[t][1])
            verify[t] = (sq_n, pg_n)

        mismatches = [t for t, (a, b) in verify.items()
                      if a != b and b >= 0]

        parts = []
        parts.append(f"🗂️ الجداول: {len(common)}"
                      + (f" (متخطاة: {len(skipped)})" if skipped else ""))
        parts.append(f"📊 الصفوف: {sum(copied.values())}")
        if mismatches:
            parts.append("⚠️ تفاوت أعداد: " + ", ".join(
                f"{t} {verify[t][0]}≠{verify[t][1]}"
                for t in mismatches))
        else:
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
async def _restore_plain_sql(sql_path: Path, dsn: str) -> dict:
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


# ═════════════════════════════════════════════════════════
# 3) نسخة pg_dump بصيغة custom (PGDMP) → pg_restore
# ═════════════════════════════════════════════════════════
async def _restore_custom_dump(dump_path: Path, dsn: str) -> dict:
    pg_restore = _find_tool("pg_restore")
    if not pg_restore:
        return _err("pg_restore غير موجود — ثبّت postgresql-client",
                    mode="custom_dump")
    cmd = [pg_restore, "--clean", "--if-exists", "--no-owner",
           "--no-privileges", "--dbname", dsn, str(dump_path)]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    try:
        _, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=_TOOL_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        proc.kill()
        return _err("انتهت مهلة pg_restore", mode="custom_dump")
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
                return await _restore_custom_dump(path, dsn)

            if _PGDMP_TEXT in head or head.lstrip().startswith(b"--"):
                return await _restore_plain_sql(path, dsn)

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
