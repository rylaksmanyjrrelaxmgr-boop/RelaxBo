"""Integration regression tests for the banned-word caller fallback branch.

These tests execute the actual AST branch from handlers_message.py rather than
checking its shape. They intentionally stub Telegram side effects.
"""

import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace


_REPO_ROOT = Path(__file__).resolve().parents[1]
_SOURCE = (_REPO_ROOT / "handlers" / "handlers_message.py").read_text(
    encoding="utf-8"
)
_TREE = ast.parse(_SOURCE)
_FALLBACK_BRANCH_CANDIDATES = [
    node for node in ast.walk(_TREE)
    if isinstance(node, ast.If)
    and isinstance(node.test, ast.Name)
    and node.test.id == "_banned_words_enabled"
    and any(
        isinstance(child, ast.Call)
        and isinstance(child.func, ast.Name)
        and child.func.id == "_bwm_check_nonblocking"
        for child in ast.walk(node)
    )
]
if len(_FALLBACK_BRANCH_CANDIDATES) != 1:
    raise AssertionError(
        "Expected exactly one banned-word caller branch containing "
        "_bwm_check_nonblocking; found "
        f"{len(_FALLBACK_BRANCH_CANDIDATES)}"
    )
_FALLBACK_BRANCH = _FALLBACK_BRANCH_CANDIDATES[0]


class _Logger:
    def warning(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass


class _MessageHandlers:
    deleted = False

    @staticmethod
    async def _delete_and_warn(*args, **kwargs):
        _MessageHandlers.deleted = True


def _compile_actual_caller_branch(namespace):
    wrapper = ast.parse("async def _run_banned_word_branch():\\n    pass\\n")
    function = wrapper.body[0]
    function.body = [_FALLBACK_BRANCH]
    ast.fix_missing_locations(wrapper)
    exec(compile(wrapper, "<bwm-caller-branch>", "exec"), namespace)
    return namespace["_run_banned_word_branch"]


class BannedWordCallerFallbackFlowTests(unittest.IsolatedAsyncioTestCase):
    def _namespace(self, primary_result, words, *, wait_for=None):
        calls = {"fetch_words": 0, "strict_flags": []}
        asyncio_api = SimpleNamespace(
            wait_for=wait_for or asyncio.wait_for,
            TimeoutError=asyncio.TimeoutError,
        )

        async def primary_check(*args):
            return primary_result

        async def fetch_words(chat_id, *, raise_on_error=False):
            calls["fetch_words"] += 1
            calls["strict_flags"].append(raise_on_error)
            return words

        def legacy_match(text, word):
            return word == "blocked" and "blocked" in text

        _MessageHandlers.deleted = False
        namespace = {
            "asyncio": asyncio_api,
            "logger": _Logger(),
            "_banned_words_enabled": True,
            "_HAS_BWM": True,
            "BannedWordsManager": object(),
            "_bwm_check_nonblocking": primary_check,
            "get_banned_words_cached": fetch_words,
            "_contains_banned_word": legacy_match,
            "MessageHandlers": _MessageHandlers,
            "_normalize_text": lambda value: value,
            "ctx": SimpleNamespace(analysis_text="this is blocked"),
            "chat_id": -100123,
            "user_id": 42,
            "settings": {},
            "is_anonymous": False,
            "update": object(),
            "context": object(),
        }
        return namespace, calls

    async def test_unavailable_primary_runs_legacy_fallback_and_deletes_match(self):
        namespace, calls = self._namespace(None, ["blocked"])
        run_branch = _compile_actual_caller_branch(namespace)

        await run_branch()

        self.assertEqual(calls["fetch_words"], 1)
        self.assertEqual(calls["strict_flags"], [False])
        self.assertTrue(_MessageHandlers.deleted)

    async def test_completed_primary_no_match_does_not_run_fallback(self):
        namespace, calls = self._namespace("", ["blocked"])
        run_branch = _compile_actual_caller_branch(namespace)

        await run_branch()

        self.assertEqual(calls["fetch_words"], 0)
        self.assertFalse(_MessageHandlers.deleted)

    async def test_outer_wait_for_timeout_does_not_block_message_handler(self):
        timeouts = []

        async def timeout_wait(awaitable, timeout):
            timeouts.append(timeout)
            awaitable.close()
            raise asyncio.TimeoutError()

        namespace, calls = self._namespace(
            None, ["blocked"], wait_for=timeout_wait
        )
        run_branch = _compile_actual_caller_branch(namespace)

        await run_branch()

        self.assertEqual(timeouts, [1.5])
        self.assertEqual(calls["fetch_words"], 0)
        self.assertFalse(_MessageHandlers.deleted)

    async def test_fallback_fetch_timeout_does_not_delete_message(self):
        namespace, calls = self._namespace(None, ["blocked"])

        async def fetch_timeout(chat_id, *, raise_on_error=False):
            calls["fetch_words"] += 1
            calls["strict_flags"].append(raise_on_error)
            raise asyncio.TimeoutError()

        namespace["get_banned_words_cached"] = fetch_timeout
        run_branch = _compile_actual_caller_branch(namespace)

        await run_branch()

        self.assertEqual(calls["fetch_words"], 1)
        self.assertEqual(calls["strict_flags"], [False])
        self.assertFalse(_MessageHandlers.deleted)


if __name__ == "__main__":
    unittest.main()
