"""Focused tests for moderation stage latency diagnostics."""
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

# Import only the target module, avoiding eager imports of every handler.
_handlers_package = types.ModuleType("handlers")
_handlers_package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "handlers")
]
_previous_handlers_modules = {
    name: module for name, module in sys.modules.items()
    if name == "handlers" or name.startswith("handlers.")
}
sys.modules["handlers"] = _handlers_package
try:
    import handlers.handlers_message as handlers_message
finally:
    for name in list(sys.modules):
        if name == "handlers" or name.startswith("handlers."):
            if name not in _previous_handlers_modules:
                sys.modules.pop(name, None)
    sys.modules.update(_previous_handlers_modules)


class ModerationStageTimingTests(unittest.TestCase):
    def test_slow_stage_is_logged_with_stage_and_elapsed_time(self):
        with patch.object(
            handlers_message.time, "monotonic", side_effect=(10.0, 10.4)
        ), patch.object(handlers_message.logger, "warning") as warning:
            elapsed = handlers_message._log_moderation_stage(
                "telegram_delete", 10.0, -100123, "banned_word"
            )

        self.assertAlmostEqual(elapsed, 400.0)
        warning.assert_called_once()
        self.assertIn("MODERATION-STAGE", warning.call_args.args[0])
        self.assertEqual(warning.call_args.args[1], "telegram_delete")
        self.assertEqual(warning.call_args.args[2], 400.0)

    def test_fast_stage_does_not_emit_warning(self):
        with patch.object(
            handlers_message.time, "monotonic", side_effect=(10.0, 10.1)
        ), patch.object(handlers_message.logger, "warning") as warning:
            elapsed = handlers_message._log_moderation_stage(
                "delete_permission", 10.0, -100123, "banned_word"
            )

        self.assertAlmostEqual(elapsed, 100.0)
        warning.assert_not_called()


if __name__ == "__main__":
    unittest.main()
