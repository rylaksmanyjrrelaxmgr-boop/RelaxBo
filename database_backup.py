#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
database_backup.py - دوال النسخ الاحتياطي والاستعادة (v7.4.8)
================================================================================
BackupMixin:
  - _compress_backup      : ضغط ملف النسخة الاحتياطية بـ gzip
  - _check_tool_exists    : التحقق من وجود أداة (pg_dump, mysqldump, ...)
  - _find_pg_tool         : البحث عن pg_dump/pg_restore مع دعم الإصدارات
  - backup_database       : إنشاء نسخة احتياطية (PostgreSQL/MySQL/SQLite)
  - restore_database      : استعادة نسخة احتياطية
  - vacuum_database       : VACUUM/OPTIMIZE لقاعدة البيانات
  - backup_auto_replies   : نسخ الردود التلقائية إلى JSON

🆕 v7.4.8 (ASYNC-IO-FIX — CRITICAL):
  🔴 FIX-B1 (CRITICAL): _compress_backup — نقل كل عمليات gzip + file I/O
      إلى asyncio.to_thread.
      السبب الجذري المُكتشف من السجل:
        🐢 sleep overshoot: delay=60000ms actual=64013ms overshoot=4013ms
        ✅ نسخة احتياطية: backup_20261013_181338.db (6.62s)
        + CPU 86% (نافذة 1.2s)
      السبب: gzip.open() + shutil.copyfileobj() يُنفَّذان **متزامنين**
      داخل دالة async → يحجبان event loop لـ 6.6 ثانية. خلال هذه
      المدة، كل asyncio.sleep في المهام الأخرى يتأخر بنفس المقدار
      (sleep overshoot = 4s)، و CPU يقفز لأن كل العمل يُضغط في ثريد
      واحد بدون dispatch async.
      الإصلاح: نقل العملية بالكامل إلى thread منفصل عبر
      asyncio.to_thread → event loop يبقى حرّاً.

  🔴 FIX-B2: restore_database — gzip decompress + file I/O إلى
      asyncio.to_thread (نفس المشكلة).

  🟠 FIX-B3: backup_database (SQLite) — shutil.copy2 fallback إلى
      asyncio.to_thread.

  🟠 FIX-B4: restore_database (SQLite) — shutil.copy2 إلى
      asyncio.to_thread.

  🟡 FIX-B5: فحص حجم gz قبل decompress (منع OOM على ملفات ضخمة).

  🟡 FIX-B6: تنظيف ملفات decompress الوسيطة بعد الاستعادة.

  🟡 FIX-B7: توثيق أوضح + تنظيف كود.

🆕 v7.4.7 — محفوظ:
  🔴 FIX: دعم pg_dump/pg_restore بإصدارات متعددة (pg_dump-17/16/15/...)
  🔴 FIX: رسائل خطأ توضح طريقة الإصلاح (تثبيت postgresql-client)
================================================================================
"""

import os
import re
import json
import gzip
import shutil
import sqlite3
import asyncio
import logging
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from postgres_cli import prepare_pg_cli_auth, remove_pgpass_file
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


def _restrict_backup_permissions(path: Path) -> None:
    """Require private POSIX permissions; remove the artifact if enforcement fails."""
    if os.name != "posix":
        return
    try:
        os.chmod(path, 0o600)
        mode = os.stat(path, follow_symlinks=False).st_mode
        if (mode & 0o077) != 0:
            raise PermissionError("backup permissions remain accessible to group/others")
    except OSError as exc:
        # A database dump must never be reported as successful when it may be
        # readable by other OS users. Remove the unsafe artifact before failing.
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.critical(
                "تعذر حذف نسخة احتياطية غير آمنة بعد فشل الصلاحيات: %s",
                path.name)
        raise PermissionError(
            "تعذر ضمان صلاحيات النسخة الاحتياطية الخاصة (0600)"
        ) from exc


def _parse_mysql_database_url(database_url: str):
    """Parse mysql:// or mysql+asyncmy:// URLs with percent-decoded fields."""
    parsed = urlsplit(str(database_url or "").strip())
    if parsed.scheme.lower() not in ("mysql", "mysql+asyncmy"):
        raise ValueError("Unsupported MySQL DATABASE_URL scheme")
    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    host = parsed.hostname or ""
    port = parsed.port or 3306
    database = unquote(parsed.path.lstrip("/"))
    fields = (username, password, host, database)
    if not username or not host or not database:
        raise ValueError("MySQL DATABASE_URL is missing user, host, or database")
    if any(any(ch in value for ch in ("\r", "\n", "\x00"))
           for value in fields):
        raise ValueError("MySQL connection fields contain unsupported control characters")
    return username, password, host, port, database


def _mysql_option_value(value: str) -> str:
    """Quote a MySQL option-file value without allowing line injection."""
    value = str(value)
    if any(ch in value for ch in ("\r", "\n", "\x00")):
        raise ValueError("MySQL option value contains unsupported control characters")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


# 🆕 v7.4.8 FIX-B5: حد أقصى لحجم الملف المضغوط قبل decompress.
# السبب: منع OOM عند محاولة استعادة ملف ضخم (نظرياً GZIP يمكن
# أن ينتج ملفاً أكبر بكثير من المضغوط).
_MAX_DECOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB

# حجم buffer لـ gzip (64KB يحقق توازناً جيداً بين السرعة والذاكرة)
_GZIP_CHUNK_SIZE = 65536
_SUBPROCESS_TIMEOUT_SECONDS = 900.0

def _atomic_restore_sqlite(source: Path, destination: Path) -> None:
    """Validate a staged SQLite copy, then atomically replace the live database."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{destination.name}.restore_", suffix=".tmp",
        dir=str(destination.parent))
    os.close(fd)
    staged = Path(temp_name)
    try:
        shutil.copyfile(str(source), str(staged))
        with staged.open("rb") as handle:
            os.fsync(handle.fileno())

        check = sqlite3.connect(str(staged))
        try:
            result = check.execute("PRAGMA quick_check").fetchone()
            if not result or result[0] != "ok":
                raise sqlite3.DatabaseError(
                    f"SQLite restore failed integrity check: {result!r}")
        finally:
            check.close()

        # Keep the existing database's access mode where possible.
        if destination.exists():
            os.chmod(staged, destination.stat().st_mode & 0o777)
        elif os.name == "posix":
            os.chmod(staged, 0o600)

        os.replace(str(staged), str(destination))
        if os.name == "posix":
            dir_fd = os.open(str(destination.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    finally:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            logger.warning("تعذر حذف ملف استعادة SQLite المؤقت: %s",
                           staged.name)



def _decompress_gzip_limited(source: Path) -> Path:
    """Expand gzip to a private temporary file with a hard output-size limit."""
    fd, name = tempfile.mkstemp(prefix="relax_restore_", suffix=".bin")
    target = Path(name)
    total = 0
    try:
        with os.fdopen(fd, "wb") as output, gzip.open(source, "rb") as compressed:
            while True:
                chunk = compressed.read(_GZIP_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > _MAX_DECOMPRESSED_BYTES:
                    raise ValueError(
                        "gzip restore exceeds the maximum expanded size "
                        f"({_MAX_DECOMPRESSED_BYTES} bytes)")
                output.write(chunk)
        return target
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            target.unlink(missing_ok=True)
        except OSError:
            logger.warning("تعذر حذف ملف gzip المؤقت بعد فشل التفريغ: %s",
                           target)
        raise


async def _communicate_process(process, timeout=_SUBPROCESS_TIMEOUT_SECONDS):
    """Bound subprocess lifetime and always reap it after timeout/cancellation."""
    communicate_task = asyncio.create_task(process.communicate())
    try:
        return await asyncio.wait_for(
            asyncio.shield(communicate_task), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if process.returncode is None:
            process.kill()
        try:
            await communicate_task
        except Exception:
            await process.wait()
        raise


class BackupMixin:
    """Mixin يحتوي كل دوال النسخ الاحتياطي والاستعادة"""

    # =====================================================================
    # 1) ضغط النسخة الاحتياطية
    # 🆕 v7.4.8 FIX-B1 (CRITICAL): كل العملية async via to_thread
    # =====================================================================

    async def _compress_backup(self, file_path: Path) -> Optional[Path]:
        """
        يضغط ملف بـ gzip.

        🔴 v7.4.8 FIX-B1 (CRITICAL): كان الكود السابق يستخدم
        gzip.open() + shutil.copyfileobj() **متزامنين** داخل دالة
        async. على ملف DB بحجم بضع مئات MB، العملية تستغرق 3-8 ثواني
        وتحجب event loop تماماً → sleep overshoot = ~4s، CPU spike.

        الإصلاح: نقل العملية بالكامل إلى thread منفصل عبر
        asyncio.to_thread → event loop يبقى حرّاً.
        """
        try:
            compressed_path = file_path.with_suffix(
                file_path.suffix + ".gz"
            )

            # 🆕 FIX-B1: العملية كاملة في thread منفصل
            def _do_compress() -> bool:
                """ينفّذ الضغط في thread worker (لا يحجب الـ loop)."""
                with open(file_path, "rb") as f_in:
                    with gzip.open(compressed_path, "wb") as f_out:
                        shutil.copyfileobj(
                            f_in, f_out, length=_GZIP_CHUNK_SIZE,
                        )
                # التحقق من صلاحية الملف المضغوط
                if (not compressed_path.exists()
                        or compressed_path.stat().st_size == 0):
                    return False
                _restrict_backup_permissions(compressed_path)
                try:
                    with gzip.open(compressed_path, "rb") as f:
                        f.read(1)
                except Exception:
                    return False
                return True

            ok = await asyncio.to_thread(_do_compress)
            if not ok:
                logger.error("❌ فشل الضغط: الملف الناتج فارغ أو تالف")
                return None
            return compressed_path
        except Exception as e:
            logger.error(f"❌ فشل ضغط النسخ الاحتياطي: {e}")
            return None

    # =====================================================================
    # 2) التحقق من وجود أداة
    # =====================================================================

    async def _check_tool_exists(self, tool_name: str) -> bool:
        """
        يتحقق من وجود أداة في PATH.

        ملاحظة: shutil.which سريعة جداً (لا تستدعي subprocess) —
        لا حاجة لـ to_thread.
        """
        return shutil.which(tool_name) is not None

    # =====================================================================
    # 2.b) البحث عن pg_dump / pg_restore مع دعم الإصدارات
    # =====================================================================

    async def _find_pg_tool(self, base_name: str) -> Optional[str]:
        """
        يبحث عن pg_dump / pg_restore / mysqldump / mysql في عدة إصدارات.
        يُرجع المسار الكامل أو None.

        ملاحظة: shutil.which سريعة — لا حاجة لـ to_thread.
        """
        candidates = (
            base_name,
            f"{base_name}-17",
            f"{base_name}-16",
            f"{base_name}-15",
            f"{base_name}-14",
            f"{base_name}-13",
            f"{base_name}-12",
        )
        for candidate in candidates:
            path = shutil.which(candidate)
            if path:
                return path
        return None

    # =====================================================================
    # 3) إنشاء نسخة احتياطية
    # =====================================================================

    async def backup_database(
        self,
        backup_path: Optional[Path] = None,
        compress: bool = True,
    ) -> bool:
        try:
            if self.USE_POSTGRES:
                pg_dump_path = await self._find_pg_tool("pg_dump")
                if not pg_dump_path:
                    logger.error(
                        "❌ pg_dump غير موجود — تثبيت postgresql-client "
                        "مطلوب. في Dockerfile أضف: postgresql-client"
                    )
                    return False

                backup_file = (
                    backup_path
                    or self.PATHS.BACKUPS
                    / f"backup_{self.TimeUtils.mecca_now().strftime('%Y%m%d_%H%M%S')}.dump"
                )
                backup_file.parent.mkdir(parents=True, exist_ok=True)

                safe_dsn, child_env, pgpass_path = prepare_pg_cli_auth(
                    self.DATABASE_URL)
                try:
                    cmd = [
                        pg_dump_path,
                        "--clean",
                        "--if-exists",
                        "--no-owner",
                        "--no-privileges",
                        "--file",
                        str(backup_file),
                        safe_dsn,
                    ]
                    process = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=child_env,
                    )
                    try:
                        stdout, stderr = await _communicate_process(process)
                    except asyncio.TimeoutError:
                        logger.error(
                            "❌ انتهت مهلة pg_dump بعد %.0f ثانية",
                            _SUBPROCESS_TIMEOUT_SECONDS)
                        try:
                            backup_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        return False
                    except asyncio.CancelledError:
                        # The helper kills and reaps pg_dump; never leave its
                        # partial output where it could be mistaken for a backup.
                        try:
                            backup_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise

                    if process.returncode != 0:
                        logger.error("❌ pg_dump فشل: %s",
                                     (stderr or b"").decode(errors="replace")[-1000:])
                        try:
                            backup_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        return False
                    if not backup_file.is_file() or backup_file.stat().st_size <= 0:
                        logger.error("❌ pg_dump returned success but produced no usable file")
                        try:
                            backup_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        return False
                    _restrict_backup_permissions(backup_file)

                    if compress:
                        compressed = await self._compress_backup(backup_file)
                        if compressed:
                            backup_file = compressed
                    if not backup_file.is_file() or backup_file.stat().st_size <= 0:
                        logger.error("❌ PostgreSQL backup output is missing or empty")
                        return False

                    logger.info(
                        f"✅ نسخة احتياطية PostgreSQL: {backup_file.name}"
                    )
                    return True
                finally:
                    remove_pgpass_file(pgpass_path)

            elif self.USE_MYSQL:
                mysqldump_path = await self._find_pg_tool("mysqldump")
                if not mysqldump_path:
                    logger.error(
                        "❌ mysqldump غير موجود — تثبيت mysql-client "
                        "مطلوب."
                    )
                    return False

                try:
                    user, password, host, port, database = (
                        _parse_mysql_database_url(self.DATABASE_URL))
                except (TypeError, ValueError) as parse_error:
                    logger.error(
                        "❌ فشل تحليل DATABASE_URL لـ MySQL: %s",
                        type(parse_error).__name__)
                    return False
                backup_file = (
                    backup_path
                    or self.PATHS.BACKUPS
                    / f"backup_{self.TimeUtils.mecca_now().strftime('%Y%m%d_%H%M%S')}.sql"
                )
                backup_file.parent.mkdir(parents=True, exist_ok=True)

                with tempfile.NamedTemporaryFile(
                    mode="w", delete=False
                ) as f:
                    f.write(
                        "[client]\n"
                        f"user={_mysql_option_value(user)}\n"
                        f"password={_mysql_option_value(password)}\n")
                    f.flush()
                    temp_pass_file = f.name

                try:
                    cmd = [
                        mysqldump_path,
                        f"--defaults-extra-file={temp_pass_file}",
                        f"--host={host}",
                        f"--port={port}",
                        "--single-transaction",
                        "--routines",
                        "--triggers",
                        database,
                        "--result-file",
                        str(backup_file),
                    ]
                    process = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    try:
                        stdout, stderr = await _communicate_process(process)
                    except asyncio.TimeoutError:
                        logger.error("❌ انتهت مهلة mysqldump بعد %.0f ثانية",
                                     _SUBPROCESS_TIMEOUT_SECONDS)
                        try:
                            backup_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        return False
                    except asyncio.CancelledError:
                        # Cancellation kills/reaps mysqldump in the helper;
                        # remove any partial output before propagating it.
                        try:
                            backup_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise

                    if process.returncode != 0:
                        logger.error(
                            "❌ mysqldump فشل: %s",
                            (stderr or b"").decode(errors="replace")[-1000:])
                        try:
                            backup_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        return False
                    if not backup_file.is_file() or backup_file.stat().st_size <= 0:
                        logger.error("❌ mysqldump returned success but produced no usable file")
                        try:
                            backup_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        return False
                    _restrict_backup_permissions(backup_file)

                    if compress:
                        compressed = await self._compress_backup(backup_file)
                        if compressed:
                            backup_file = compressed

                    logger.info(
                        f"✅ نسخة احتياطية MySQL: {backup_file.name}"
                    )
                    return True
                finally:
                    try:
                        os.unlink(temp_pass_file)
                    except Exception:
                        pass

            else:
                # SQLite
                backup_file = (
                    backup_path
                    or self.PATHS.BACKUPS
                    / f"backup_{self.TimeUtils.mecca_now().strftime('%Y%m%d_%H%M%S')}.db"
                )
                backup_file.parent.mkdir(parents=True, exist_ok=True)
                if backup_file.exists():
                    backup_file.unlink()

                try:
                    async with self.connection() as conn:
                        await conn.execute(f"VACUUM INTO '{backup_file}'")
                    logger.info(
                        f"✅ نسخ احتياطي SQLite (VACUUM INTO): "
                        f"{backup_file.name}"
                    )
                except Exception as e:
                    logger.warning(
                        f"⚠️ VACUUM INTO فشل ({e})، سيتم النسخ المباشر"
                    )
                    async with self.connection() as conn:
                        await conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    # 🆕 FIX-B3: shutil.copy2 إلى thread منفصل
                    await asyncio.to_thread(
                        shutil.copy2,
                        str(self.PATHS.DB),
                        str(backup_file),
                    )

                if not backup_file.is_file() or backup_file.stat().st_size <= 0:
                    logger.error("❌ SQLite backup output is missing or empty")
                    return False
                _restrict_backup_permissions(backup_file)

                if compress:
                    compressed = await self._compress_backup(backup_file)
                    if compressed:
                        backup_file = compressed

                return True

        except Exception as e:
            logger.error(f"❌ فشل النسخ الاحتياطي: {e}", exc_info=True)
            return False

    # =====================================================================
    # 4) استعادة نسخة احتياطية
    # =====================================================================

    async def restore_database(
        self,
        backup_path: Path,
        decompress: bool = True,
    ) -> bool:
        decompressed_temp: Optional[Path] = None
        try:
            if not backup_path.exists():
                gz_path = backup_path.with_suffix(
                    backup_path.suffix + ".gz"
                )
                if gz_path.exists():
                    backup_path = gz_path
                else:
                    # Never guess a backup by a broad filename prefix: that
                    # can silently restore an older/unrelated sibling file.
                    logger.error(
                        "❌ ملف النسخ الاحتياطي غير موجود: %s",
                        backup_path)
                    return False

            # Decompress in a worker thread and enforce the limit against
            # actual expanded bytes, not the compressed input size. Always use
            # a unique temporary path; never trust/reuse a stale sibling file.
            if backup_path.suffix == ".gz" and decompress:
                try:
                    decompressed_temp = await asyncio.to_thread(
                        _decompress_gzip_limited, backup_path)
                    backup_path = decompressed_temp
                except Exception as _dc_e:
                    logger.error("❌ فشل تفريغ gz: %s", _dc_e)
                    return False

            if self.USE_POSTGRES:
                pg_restore_path = await self._find_pg_tool("pg_restore")
                if not pg_restore_path:
                    logger.error(
                        "❌ pg_restore غير موجود — تثبيت "
                        "postgresql-client مطلوب."
                    )
                    return False

                # Keep URI passwords out of argv/process listings and bound
                # the restore process lifetime. The helper owns pgpass cleanup.
                safe_dsn, child_env, pgpass_path = prepare_pg_cli_auth(
                    self.DATABASE_URL)
                try:
                    cmd = [
                        pg_restore_path,
                        "--clean",
                        "--if-exists",
                        "--single-transaction",
                        "--no-owner",
                        "--no-privileges",
                        "--dbname",
                        safe_dsn,
                        str(backup_path),
                    ]
                    process = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=child_env,
                    )
                    stdout, stderr = await _communicate_process(process)

                    if process.returncode != 0:
                        logger.error(
                            "❌ pg_restore فشل: %s",
                            stderr.decode(errors="replace")[-4000:])
                        return False

                    logger.info("✅ استعادة PostgreSQL تمت بنجاح")
                    return True
                finally:
                    remove_pgpass_file(pgpass_path)

            elif self.USE_MYSQL:
                mysql_path = await self._find_pg_tool("mysql")
                if not mysql_path:
                    logger.error(
                        "❌ mysql غير موجود — تثبيت mysql-client مطلوب."
                    )
                    return False

                # Parse credentials with URL semantics (percent escapes and
                # IPv6 included); never put the password in process arguments.
                user, password, host, port, database = (
                    _parse_mysql_database_url(self.DATABASE_URL))
                with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", delete=False
                ) as credentials:
                    credentials.write(
                        "[client]\n"
                        f"user={_mysql_option_value(user)}\n"
                        f"password={_mysql_option_value(password)}\n"
                        f"host={_mysql_option_value(host)}\n"
                        f"port={port}\n"
                    )
                    credentials.flush()
                    temp_pass_file = credentials.name

                try:
                    cmd = [
                        mysql_path,
                        f"--defaults-extra-file={temp_pass_file}",
                        f"--database={database}",
                    ]
                    # Feed the dump on stdin instead of constructing a mysql
                    # "source ..." command from a filesystem path.
                    with backup_path.open("rb") as sql_input:
                        process = await asyncio.create_subprocess_exec(
                            *cmd,
                            stdin=sql_input,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                        )
                        stdout, stderr = await _communicate_process(process)
                    if process.returncode != 0:
                        logger.error(
                            "❌ mysql restore failed: %s",
                            stderr.decode(errors="replace")[-4000:])
                        return False
                    return True
                finally:
                    try:
                        os.unlink(temp_pass_file)
                    except OSError:
                        logger.warning(
                            "تعذر حذف ملف اعتماد MySQL المؤقت: %s",
                            temp_pass_file)

            else:
                # SQLite
                await self.close()
                # Stage and validate beside the live DB, then replace atomically.
                await asyncio.to_thread(
                    _atomic_restore_sqlite,
                    backup_path,
                    self.PATHS.DB,
                )
                await self.initialize()

                if (
                    self._secondary_index_task is None
                    or self._secondary_index_task.done()
                ):
                    self._secondary_index_task = asyncio.create_task(
                        self._create_secondary_indexes([])
                    )

                if self.CACHE_AVAILABLE and (
                    self._cache_cleanup_task is None
                    or self._cache_cleanup_task.done()
                ):
                    from database import cache_cleanup_task
                    self._cache_cleanup_task = asyncio.create_task(
                        cache_cleanup_task()
                    )

                logger.info("✅ استعادة SQLite تمت بنجاح")
                return True

        except Exception as e:
            logger.error(f"❌ فشل الاستعادة: {e}", exc_info=True)
            return False
        finally:
            # 🆕 FIX-B6: تنظيف الملف المؤقت بعد الاستعادة
            if (decompressed_temp is not None
                    and decompressed_temp.exists()):
                try:
                    decompressed_temp.unlink()
                    logger.debug(
                        f"🧹 تنظيف ملف مؤقت: {decompressed_temp.name}"
                    )
                except Exception as _ce:
                    logger.debug(
                        f"تنظيف decompress temp: {_ce}"
                    )

    # =====================================================================
    # 5) VACUUM / OPTIMIZE
    # =====================================================================

    async def vacuum_database(self, analyze: bool = False) -> bool:
        try:
            if self.USE_POSTGRES:
                async with self.connection() as conn:
                    await conn.execute(
                        "VACUUM ANALYZE" if analyze else "VACUUM"
                    )

            elif self.USE_MYSQL:
                async with self.connection() as conn:
                    await conn.execute(
                        "OPTIMIZE TABLE users, user_channels, posts, "
                        "subscriptions, user_penalties, banned_words, "
                        "auto_replies"
                    )

            else:
                async with self.connection() as conn:
                    await conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    if analyze:
                        await conn.execute("ANALYZE")

                def _vacuum():
                    conn = sqlite3.connect(str(self.PATHS.DB))
                    try:
                        conn.execute("VACUUM")
                    finally:
                        conn.close()

                await asyncio.to_thread(_vacuum)

            logger.info(f"✅ VACUUM{' ANALYZE' if analyze else ''} تم")
            return True

        except Exception as e:
            logger.error(f"❌ فشل VACUUM/OPTIMIZE: {e}")
            return False

    # =====================================================================
    # 6) نسخ الردود التلقائية إلى JSON
    # =====================================================================

    async def backup_auto_replies(self) -> int:
        replies = await self.fetchall("SELECT * FROM auto_replies")
        if not replies:
            return 0

        timestamp = self.TimeUtils.utc_now().strftime("%Y%m%d_%H%M%S")
        backup_file = (
            self.PATHS.BACKUPS / f"auto_replies_backup_{timestamp}.json"
        )
        backup_file.parent.mkdir(parents=True, exist_ok=True)

        def _write_json():
            with open(backup_file, "w", encoding="utf-8") as f:
                json.dump(replies, f, ensure_ascii=False, indent=2)

        await asyncio.to_thread(_write_json)
        return len(replies)


# ═══════════════════════════════════════════════════════════════════════
# التصدير
# ═══════════════════════════════════════════════════════════════════════

__all__ = ["BackupMixin"]