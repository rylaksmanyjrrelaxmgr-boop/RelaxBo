"""Security settings must not fail open when the database is unavailable."""
import ast
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "handlers" / "handlers_message.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
FUNCTION = next(
    node for node in TREE.body
    if isinstance(node, ast.AsyncFunctionDef)
    and node.name == "get_security_settings_cached"
)


class _Logger:
    def debug(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass


class _SettingsCache:
    def __init__(self, value=None, error=None):
        self.value = value
        self.error = error
        self.writes = []

    async def get_security(self, _chat_id):
        if self.error:
            raise self.error
        return self.value

    async def set_security(self, chat_id, settings):
        self.writes.append((chat_id, settings))


class _Database:
    def __init__(self, value=None, error=None):
        self.value = value
        self.error = error
        self.calls = 0

    async def get_security_settings(self, _chat_id):
        self.calls += 1
        if self.error:
            raise self.error
        return self.value


def _load(cache, db, local_cache, *, ttl=15.0):
    namespace = {
        "time": time,
        "_sec_settings_local_cache": local_cache,
        "_SEC_SETTINGS_LOCAL_TTL": ttl,
        "_SEC_SETTINGS_LOCAL_MAX": 100,
        "settings_cache": cache,
        "DB": db,
        "_row_to_dict_local": lambda value: value if isinstance(value, dict) else {},
        "logger": _Logger(),
    }
    module = ast.Module(body=[FUNCTION], type_ignores=[])
    exec(
        compile(ast.fix_missing_locations(module), "<security-settings-test>", "exec"),
        namespace,
    )
    return namespace["get_security_settings_cached"]


class SecuritySettingsDatabaseFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_local_cache_is_used_without_database_access(self):
        expected = {"delete_banned_words": True}
        cache = _SettingsCache()
        db = _Database(error=RuntimeError("database offline"))
        fn = _load(cache, db, {123: (expected, time.monotonic())})

        self.assertIs(await fn(123), expected)
        self.assertEqual(db.calls, 0)

    async def test_recent_stale_settings_are_used_during_database_outage(self):
        expected = {"delete_banned_words": True, "antiflood_enabled": True}
        cache = _SettingsCache(error=RuntimeError("cache offline"))
        db = _Database(error=RuntimeError("database offline"))
        local = {123: (expected, time.monotonic() - 20)}
        fn = _load(cache, db, local)

        self.assertIs(await fn(123), expected)

    async def test_no_cached_settings_and_database_failure_propagates(self):
        cache = _SettingsCache()
        db = _Database(error=RuntimeError("database offline"))
        fn = _load(cache, db, {})

        with self.assertRaisesRegex(RuntimeError, "Security settings unavailable"):
            await fn(123)

    async def test_missing_database_row_remains_a_valid_empty_configuration(self):
        cache = _SettingsCache()
        db = _Database(value=None)
        local = {}
        fn = _load(cache, db, local)

        self.assertEqual(await fn(123), {})
        self.assertEqual(db.calls, 1)
        self.assertEqual(local[123][0], {})


if __name__ == "__main__":
    unittest.main()
