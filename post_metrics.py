"""Database-backed published-post metrics.

The publication timestamp is authoritative for reporting posts published in a
window. Creation time is retained only as a compatibility fallback for older
schemas that do not have the publication timestamp column.
"""
from typing import Optional


def _count_value(row) -> int:
    if isinstance(row, dict):
        value = (row.get("n") or row.get("count")
                 or row.get("COUNT(*)") or 0)
    else:
        try:
            value = row[0]
        except (TypeError, IndexError, KeyError):
            value = 0
    return int(value or 0)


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
        except Exception:
            continue
        if row is None:
            return 0
        try:
            return _count_value(row)
        except (TypeError, ValueError, OverflowError):
            continue
    return None
