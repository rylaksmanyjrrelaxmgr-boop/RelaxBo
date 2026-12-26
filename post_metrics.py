"""Database-backed published-post metrics.

Publication time is authoritative. The sent timestamp is the compatibility
fallback for schemas that predate published_at; creation time is last resort.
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
    sqlstate = getattr(error, "sqlstate", None) or getattr(error, "pgcode", None)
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
            "WHERE published = 1 AND sent_at IS NOT NULL "
            f"AND sent_at > {window}",
        )
    if db_type == "mysql":
        window = f"NOW() - INTERVAL {hours} HOUR"
        return (
            "SELECT COUNT(*) AS n FROM posts "
            "WHERE published = 1 AND published_at IS NOT NULL "
            f"AND published_at > {window}",
            "SELECT COUNT(*) AS n FROM posts "
            "WHERE published = 1 "
            f"AND created_at > {window}",
            "SELECT COUNT(*) AS n FROM posts "
            "WHERE published = 1 AND sent_at IS NOT NULL "
            f"AND sent_at > {window}",
        )
    window = f"datetime('now', '-{hours} hours')"
    return (
        "SELECT COUNT(*) AS n FROM posts "
        "WHERE published = 1 AND published_at IS NOT NULL "
        f"AND published_at > {window}",
        "SELECT COUNT(*) AS n FROM posts "
        "WHERE published = 1 AND sent_at IS NOT NULL "
        f"AND sent_at > {window}",
        "SELECT COUNT(*) AS n FROM posts "
        "WHERE published = 1 "
        f"AND created_at > {window}",
    )


async def read_posts_count_from_db(db, hours: int = 24) -> Optional[int]:
    """Return the count or None on operational/schema-unavailable failure."""
    db_type = str(getattr(db, "DB_TYPE", "sqlite")).lower()
    window_hours = max(1, int(hours))
    for sql in _queries(db_type, window_hours):
        try:
            row = await db.fetchone(sql)
        except Exception as error:
            if _is_missing_column_error(error):
                continue
            return None
        if row is None:
            return None
        try:
            return _count_value(row)
        except (TypeError, ValueError, OverflowError):
            return None
    return None
