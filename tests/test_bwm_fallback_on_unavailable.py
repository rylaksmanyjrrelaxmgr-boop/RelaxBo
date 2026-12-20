"""Regression tests for banned-word fallback when the async scan is unavailable."""

import ast
import asyncio
import unittest
from types import SimpleNamespace
from pathlib import Path
from typing import List, Optional


_REPO_ROOT = Path(__file__).resolve().parents[1]
_SOURCE = (_REPO_ROOT / "handlers" / "handlers_message.py").read_text(
    encoding="utf-8"
)
_TREE = ast.parse(_SOURCE)
_WORD_CHAR_FUNCTION = next(
    node for node in _TREE.body
    if isinstance(node, ast.FunctionDef)
    and node.name == "_bwm_is_word_char"
)
_FUNCTION = next(
    node for node in _TREE.body
    if isinstance(node, ast.AsyncFunctionDef)
    and node.name == "_bwm_check_nonblocking"
)


class _Logger:
    def debug(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass


def _load_checker(banned_words, *, wait_for=None, executor=None):
    asyncio_api = SimpleNamespace(
        wait_for=wait_for or asyncio.wait_for,
        TimeoutError=asyncio.TimeoutError,
        CancelledError=asyncio.CancelledError,
        get_running_loop=asyncio.get_running_loop,
    )
    namespace = {
        "asyncio": asyncio_api,
        "Optional": Optional,
        "List": List,
        "logger": _Logger(),
        "_HAS_BWM": True,
        "_bwm_contains": object(),
        "get_banned_words_cached": banned_words,
        "_get_bwm_executor": lambda: executor,
        "_normalize_text": lambda value: value,
        "_BWM_TATWEEL": chr(0x0640),
        "_BWM_UNIFY_TABLE": str.maketrans({}),
        "_BWM_SEP_SET": set(" -_.|/*+=~^"),
        "_bwm_word_forms": lambda word: (
            word.replace(chr(0x0640), ""),
            word.replace(chr(0x0640), ""),
        ),
    }
    module = ast.Module(
        body=[_WORD_CHAR_FUNCTION, _FUNCTION], type_ignores=[]
    )
    exec(
        compile(ast.fix_missing_locations(module), "<bwm-test>", "exec"),
        namespace,
    )
    return namespace["_bwm_check_nonblocking"]


_UTILS_SOURCE = (_REPO_ROOT / "utils.py").read_text(encoding="utf-8")
_UTILS_TREE = ast.parse(_UTILS_SOURCE)
_CACHE_FUNCTIONS = [
    node for node in _UTILS_TREE.body
    if isinstance(node, ast.AsyncFunctionDef)
    and node.name in {"_get_global_words_cached", "get_banned_words_cached"}
]


def _load_cache_reader(db, *, cache_enabled=True):
    lock = asyncio.Lock()
    namespace = {
        "asyncio": asyncio,
        "time": __import__("time"),
        "List": List,
        "logger": _Logger(),
        "DB": db,
        "_ENABLE_BANNED_WORDS_CACHE": cache_enabled,
        "_BANNED_WORDS_CACHE_TTL": 60,
        "_GLOBAL_WORDS_TTL": 1800,
        "_banned_words_cache": {},
        "_banned_words_cache_time": {},
        "_global_words_cache": [],
        "_global_words_loaded_at": 0.0,
        "_global_words_lock": asyncio.Lock(),
        "_get_or_create_banned_words_lock": lambda _chat_id: _resolved_lock(lock),
        "_normalize_word": lambda word: word.strip().lower() if isinstance(word, str) and word.strip() else None,
    }
    module = ast.Module(body=_CACHE_FUNCTIONS, type_ignores=[])
    exec(
        compile(ast.fix_missing_locations(module), "<banned-word-cache-test>", "exec"),
        namespace,
    )
    return namespace


async def _resolved_lock(lock):
    return lock


class BannedWordFallbackOnUnavailableTests(unittest.IsolatedAsyncioTestCase):
    async def test_strict_local_cache_fetch_propagates_database_errors(self):
        class BrokenDB:
            async def get_banned_words(self, _chat_id):
                raise RuntimeError("database unavailable")

        namespace = _load_cache_reader(BrokenDB())
        fetch_words = namespace["get_banned_words_cached"]
        with self.assertRaisesRegex(RuntimeError, "database unavailable"):
            await fetch_words(123, raise_on_error=True)
        self.assertEqual(await fetch_words(123), [])

    async def test_non_strict_fetch_uses_stale_local_cache_when_database_is_unavailable(self):
        class BrokenDB:
            async def get_banned_words(self, _chat_id):
                raise RuntimeError("database unavailable")

        namespace = _load_cache_reader(BrokenDB())
        namespace["_banned_words_cache"][123] = ["blocked"]
        namespace["_banned_words_cache_time"][123] = 0
        fetch_words = namespace["get_banned_words_cached"]

        self.assertEqual(await fetch_words(123), ["blocked"])

    async def test_strict_global_cache_fetch_propagates_database_errors(self):
        class PartiallyBrokenDB:
            async def get_banned_words(self, chat_id):
                if chat_id == -1:
                    raise RuntimeError("global database unavailable")
                return []

        namespace = _load_cache_reader(PartiallyBrokenDB())
        fetch_words = namespace["get_banned_words_cached"]
        with self.assertRaisesRegex(RuntimeError, "global database unavailable"):
            await fetch_words(123, raise_on_error=True)
        # Existing callers retain the legacy non-raising behavior by default.
        self.assertEqual(await fetch_words(123), [])

    async def test_empty_word_list_is_a_completed_no_match(self):
        async def get_words(_chat_id, *, raise_on_error=False):
            return []

        checker = _load_checker(get_words)
        self.assertEqual(await checker("ordinary message", 123), "")

    async def test_cache_timeout_is_reported_as_unavailable(self):
        async def get_words(_chat_id, *, raise_on_error=False):
            raise asyncio.TimeoutError()

        checker = _load_checker(get_words)
        self.assertIsNone(await checker("ordinary message", 123))

    async def test_completed_scan_without_match_is_not_unavailable(self):
        async def get_words(_chat_id, *, raise_on_error=False):
            return ["blocked"]

        checker = _load_checker(get_words)
        self.assertEqual(await checker("ordinary message", 123), "")

    async def test_completed_scan_returns_the_matching_word(self):
        async def get_words(_chat_id, *, raise_on_error=False):
            return ["blocked"]

        checker = _load_checker(get_words)
        self.assertEqual(await checker("this is blocked", 123), "blocked")


    async def test_executor_timeout_is_reported_as_unavailable(self):
        async def get_words(_chat_id, *, raise_on_error=False):
            return ["blocked"]

        async def timeout_executor_wait(awaitable, timeout):
            if timeout == 2.0:
                awaitable.cancel()
                raise asyncio.TimeoutError()
            return await asyncio.wait_for(awaitable, timeout)

        checker = _load_checker(
            get_words, wait_for=timeout_executor_wait
        )
        self.assertIsNone(await checker("ordinary message", 123))

    async def test_executor_error_is_reported_as_unavailable(self):
        async def get_words(_chat_id, *, raise_on_error=False):
            return ["blocked"]

        class BrokenExecutor:
            def submit(self, *args, **kwargs):
                raise RuntimeError("executor unavailable")

        checker = _load_checker(get_words, executor=BrokenExecutor())
        self.assertIsNone(await checker("ordinary message", 123))

    async def test_cache_fetch_is_requested_in_strict_mode(self):
        calls = []

        async def get_words(_chat_id, *, raise_on_error=False):
            calls.append(raise_on_error)
            raise RuntimeError("database temporarily unavailable")

        checker = _load_checker(get_words)
        self.assertIsNone(await checker("ordinary message", 123))
        self.assertEqual(calls, [True])

    def test_primary_scan_is_strict_but_legacy_retry_can_use_stale_cache(self):
        tree = ast.parse(_SOURCE)
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "get_banned_words_cached"
        ]
        strict_calls = [
            node for node in calls
            if any(
                keyword.arg == "raise_on_error"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is True
                for keyword in node.keywords
            )
        ]
        fallback_calls = [
            node for node in calls
            if not any(keyword.arg == "raise_on_error" for keyword in node.keywords)
        ]
        self.assertEqual(
            len(strict_calls), 1,
            "The primary scan must distinguish DB errors from an empty list.",
        )
        self.assertGreaterEqual(
            len(fallback_calls), 1,
            "The legacy retry must allow the cache helper to return stale rules.",
        )

    def test_caller_only_marks_non_none_results_as_handled(self):
        tree = ast.parse(_SOURCE)
        assignments = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name)
                and target.id == "bwm_handled"
                for target in node.targets
            )
        ]
        self.assertTrue(
            any(
                isinstance(node.value, ast.Compare)
                and isinstance(node.value.left, ast.Name)
                and node.value.left.id == "bwm_result"
                and len(node.value.ops) == 1
                and isinstance(node.value.ops[0], ast.IsNot)
                and isinstance(node.value.comparators[0], ast.Constant)
                and node.value.comparators[0].value is None
                for node in assignments
            ),
            "BWM failure must leave the legacy fallback enabled.",
        )


if __name__ == "__main__":
    unittest.main()
