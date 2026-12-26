"""Database-backed published-post metrics.

The publication timestamp is authoritative for reporting posts published in a
window. Creation time is retained only as a compatibility fallback for older
schemas that do not have the publication timestamp column.
"""
from typing import Optional


def _count_value(row) -> int:
    if isinstance(row, dict):
        value = 0
        for key in ("n", "count", "COUNT(*)"):
            if key in row and row[key] is not None:
                value = row[key]
                break
    else:
        try:
            value = row[0]
        except (TypeError, IndexError, KeyError):
            value = 0
    return int(value or 0)


def _is_missing_column_error(error: Exception) -> bool:
    """Only schema-mismatch errors may advance to a legacy metric query."""
    sqlstate = (
        getattr(error, "sqlstate", None)
        or getattr(error, "pgcode", None)
    )
    errno = getattr(error, "errno", None)
    if sqlstate in {"42703", "42S22"} or errno == 1054:
        return True

    message = str(error).lower()
    error_type = type(error).__name__.lower()
    return (
        "no such column" in message
        or "unknown column" in message
        or ("column" in message and "does not exist" in message)
        or "undefinedcolumn" in error_type
    )


def _queries(db_type: str, hours: int):
    if db_type == "postgres":
        window = f"NOW() - INTERVAL '{hours} hours'"
        return (
            "SELECT COUNT(*) AS n FROM posts "
            "WHERE published = 1 AND published_at IS NOT NULL "
            f"AND published_at > {window}",
            "SELECT COUNT(*) AS n FROM posts "
            "WHERE published = 1 "
            f"AND created_at > {window}",
            "SELECT COUNT(*) AS n FROM posts "
            "WHERE sent_at IS NOT NULL "
            f"AND sent_at > {window}",
        )
    if db_type == "mysql":
        return (
            "SELECT COUNT(*) AS n FROM posts "
            "WHERE published = 1 AND published_at IS NOT NULL "
            f"AND published_at > NOW() - INTERVAL {hours} HOUR",
            "SELECT COUNT(*) AS n FROM posts "
            "WHERE published = 1 "
            f"AND created_at > NOW() - INTERVAL {hours} HOUR",
        )
    return (
        "SELECT COUNT(*) AS n FROM posts "
        "WHERE published = 1 AND published_at IS NOT NULL "
        f"AND published_at > datetime('now', '-{hours} hours')",
        "SELECT COUNT(*) AS n FROM posts "
        "WHERE published = 1 "
        f"AND created_at > datetime('now', '-{hours} hours')",
    )


async def read_posts_count_from_db(db, hours: int = 24) -> Optional[int]:
    """Return published posts in the requested window, or None on DB failure.

    A successful zero is final: do not fall through to creation-time data,
    because that would silently change the meaning of the metric.
    """
    db_type = str(getattr(db, "DB_TYPE", "sqlite")).lower()
    window_hours = max(1, int(hours))
    for sql in _queries(db_type, window_hours):
        try:
            row = await db.fetchone(sql)
        except Exception as error:
            if _is_missing_column_error(error):
                continue
            # Connection, timeout, permission, and other operational errors
            # must not trigger more DB queries or a semantically different
            # fallback count.
            return None
        if row is None:
            # COUNT(*) always returns one row; None means the result is
            # unavailable, not a successful zero.
            return None
        try:
            return _count_value(row)
        except (TypeError, ValueError, OverflowError):
            return None
    return None
