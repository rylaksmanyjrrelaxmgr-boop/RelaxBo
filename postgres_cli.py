"""Safe authentication helpers for PostgreSQL command-line clients."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit


def _pgpass_escape(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace(":", "\\:")


def prepare_pg_cli_auth(dsn: str):
    """Return (sanitized_dsn, child_env, temporary_pgpass_path).

    Passwords from PostgreSQL URI DSNs are moved to a mode-0600 PGPASSFILE,
    so pg_dump/psql/pg_restore never receive them in argv. Keyword DSNs that
    embed a password are rejected rather than passed to process listings.
    """
    raw = str(dsn or "").strip()
    if not raw:
        raise ValueError("PostgreSQL DSN is empty")

    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in ("postgres", "postgresql",
                                     "postgresql+asyncpg"):
        if "password=" in raw.lower():
            raise ValueError(
                "PostgreSQL keyword DSN with inline password is unsupported")
        return raw, None, None

    password = unquote(parsed.password or "")
    if not password:
        return raw, None, None

    username = unquote(parsed.username or "")
    if not username:
        raise ValueError("PostgreSQL URI with password has no username")

    host = parsed.hostname or "*"
    port = str(parsed.port or "*")
    database = unquote(parsed.path.lstrip("/")) or "*"

    def esc(value: str) -> str:
        return _pgpass_escape(value)

    fd, filename = tempfile.mkstemp(prefix="relaxbo_pgpass_")
    pgpass_path = Path(filename)
    try:
        os.fchmod(fd, 0o600)
        line = ":".join(esc(v) for v in
                        (host, port, database, username, password)) + "\n"
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(line)

        host_for_uri = f"[{host}]" if ":" in host and not host.startswith("[") else host
        userinfo = quote(username, safe="")
        netloc = (f"{userinfo}@" if username else "") + host_for_uri
        if parsed.port is not None:
            netloc += f":{parsed.port}"
        scheme = ("postgresql" if parsed.scheme.lower() ==
                  "postgresql+asyncpg" else parsed.scheme)
        safe_dsn = urlunsplit((
            scheme, netloc, parsed.path, parsed.query, parsed.fragment))
        child_env = os.environ.copy()
        # Ensure libpq uses the private passfile, not an inherited password.
        child_env.pop("PGPASSWORD", None)
        child_env["PGPASSFILE"] = str(pgpass_path)
        return safe_dsn, child_env, pgpass_path
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            pgpass_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def remove_pgpass_file(path) -> None:
    if path:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            pass
