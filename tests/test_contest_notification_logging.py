"""Regression coverage for contest winner notification failures."""
import ast
import asyncio
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock


def _load_contest_cleanup():
    source = Path("bot.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    function = next(
        node for node in module.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "contest_cleanup"
    )
    function.decorator_list = []
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {
        "asyncio": asyncio,
        "Application": object,
        "logger": logging.getLogger(__name__),
        "_html_escape": lambda value: value,
    }
    exec(compile(isolated, "bot.py", "exec"), namespace)
    return namespace["contest_cleanup"], namespace


class ContestWinnerNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_telegram_failure_is_logged_with_contest_and_winner_ids(self):
        cleanup, namespace = _load_contest_cleanup()
        logger = Mock()
        namespace["logger"] = logger
        namespace["DB"] = SimpleNamespace(
            auto_declare_expired_contests=AsyncMock(return_value=[{
                "contest_id": 501,
                "winner_id": 7001,
                "title": "Test contest",
            }])
        )

        async def sleep(seconds):
            if seconds == 3600:
                raise asyncio.CancelledError()

        namespace["asyncio"] = SimpleNamespace(
            sleep=sleep,
            CancelledError=asyncio.CancelledError,
        )
        app = SimpleNamespace(bot=SimpleNamespace(
            send_message=AsyncMock(side_effect=RuntimeError("Telegram unavailable"))
        ))

        with self.assertRaises(asyncio.CancelledError):
            await cleanup(app)

        logger.error.assert_called_once()
        args = logger.error.call_args.args
        self.assertIn("CONTEST-WINNER-NOTIFICATION-FAILED", args[0])
        self.assertEqual(args[1:3], (501, 7001))
        app.bot.send_message.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
