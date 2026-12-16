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

    Passwords in URI user-info or query parameters are moved to a mode-0600
    PGPASSFILE, so PostgreSQL tools never receive them in argv. Keyword DSNs
    that embed a password are rejected rather than passed to process listings.
    """
    raw = str(dsn or "").strip()
    if not raw:
        raise ValueError("PostgreSQL DSN is empty")

    parsed = urlsplit(raw)
    if parsed.scheme.lower() not in ("postgres", "postgresql",
                                     "postgresql+asyncpg"):
        if "password=" in raw.lower() or "sslpassword=" in raw.lower():
            raise ValueError("PostgreSQL keyword DSN with inline password is unsupported")
        return raw, None, None

    # Preserve non-password query parameters byte-for-byte. Parsing and
    # rebuilding the whole query can change '+' and other URI encodings.
    query_parts = parsed.query.split("&") if parsed.query else []
    password_values = []
    safe_query_parts = []
    for part in query_parts:
        key, sep, value = part.partition("=")
        query_key = unquote(key).lower()
        if query_key == "sslpassword":
            raise ValueError(
                "PostgreSQL sslpassword URI parameter is unsupported for CLI auth")
        if query_key == "password":
            password_values.append(unquote(value) if sep else "")
        else:
            safe_query_parts.append(part)
    if len(password_values) > 1:
        raise ValueError("PostgreSQL URI contains duplicate password parameters")

    uri_password = unquote(parsed.password or "")
    query_password = password_values[0] if password_values else ""
    if uri_password and query_password and uri_password != query_password:
        raise ValueError("PostgreSQL URI contains conflicting password values")
    password = uri_password or query_password
    safe_query = "&".join(safe_query_parts)

    if not password:
        safe_dsn = urlunsplit((
            parsed.scheme, parsed.netloc, parsed.path, safe_query, parsed.fragment))
        return safe_dsn, None, None

    username = unquote(parsed.username or "")
    if not username:
        raise ValueError("PostgreSQL URI with password has no username")

    host = parsed.hostname or "*"
    port = str(parsed.port or "*")
    database = unquote(parsed.path.lstrip("/")) or "*"

    # PGPASSFILE is line-oriented: unlike ':' and '\\', CR/LF cannot
    # be safely escaped and could inject additional credential records.
    fields = (host, port, database, username, password)
    if any(any(ch in value for ch in ("\r", "\n", "\x00"))
           for value in fields):
        raise ValueError("PostgreSQL credentials contain unsupported control characters")

    # libpq expects IPv6 literals in pgpass host fields to be bracketed.
    pgpass_host = (f"[{host}]" if ":" in host and not host.startswith("[")
                   else host)

    def esc(value: str) -> str:
        return _pgpass_escape(value)

    fd, filename = tempfile.mkstemp(prefix="relaxbo_pgpass_")
    pgpass_path = Path(filename)
    try:
        os.fchmod(fd, 0o600)
        line = ":".join(esc(v) for v in
                        (pgpass_host, port, database, username, password)) + "\n"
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
            scheme, netloc, parsed.path, safe_query, parsed.fragment))
        child_env = os.environ.copy()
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
