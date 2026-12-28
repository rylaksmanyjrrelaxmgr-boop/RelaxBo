import ast
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_LOCALES = {
    "ar", "de", "en", "es", "fa", "fr", "hi", "it", "ja",
    "ko", "nl", "pl", "pt", "ru", "tr", "ur", "zh",
}


class TrialActivationConsistencyTests(unittest.TestCase):
    def test_trial_activation_grants_twenty_days_in_source(self):
        source = (ROOT / "database_subscriptions.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "activate_trial"
        )
        method_source = ast.get_source_segment(source, method)
        self.assertIn("timedelta(days=20)", method_source)
        self.assertIn("days_granted = 20", method_source)
        self.assertNotIn("timedelta(days=30)", method_source)
        self.assertNotIn("days_granted = 30", method_source)

    def test_default_trial_plan_is_twenty_days_without_duration_in_description(self):
        source = (ROOT / "database.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "_init_default_data"
        )
        assignment = next(
            node for node in method.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "default_plans"
                    for target in node.targets)
        )
        plans = ast.literal_eval(assignment.value)
        trial = next(
            plan for plan in plans
            if plan.get("name") == "تجربة" and plan.get("price") == 0
        )
        self.assertEqual(trial["duration_days"], 20)
        self.assertEqual(trial["description"], "تجربة مجانية")

    def test_legacy_trial_migration_remains_narrow_and_preserves_customization(self):
        source = (ROOT / "database.py").read_text(encoding="utf-8")
        self.assertIn(
            '"WHERE name = ? AND price = 0 AND duration_days = 30"',
            source,
        )
        self.assertIn(
            '"WHERE name = ? AND price = 0 AND description = ?"',
            source,
        )

    def test_all_seventeen_locales_omit_trial_duration_placeholder(self):
        locale_dir = ROOT / "locales"
        # translations.json is a shared translation catalog, not a locale.
        locale_files = sorted(
            path for path in locale_dir.glob("*.json")
            if path.stem in EXPECTED_LOCALES
        )
        self.assertEqual({path.stem for path in locale_files}, EXPECTED_LOCALES)
        for path in locale_files:
            with self.subTest(locale=path.stem):
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertIn("trial_activated", data)
                self.assertNotIn("{days}", data["trial_activated"])

    def test_command_and_callback_fallbacks_do_not_reintroduce_duration(self):
        command = (ROOT / "handlers" / "handlers_command.py").read_text(encoding="utf-8")
        callback = (ROOT / "handlers" / "handlers_callback.py").read_text(encoding="utf-8")
        self.assertIn('"🎉 تم تفعيل التجربة المجانية"', command)
        self.assertIn('"🎉 تم تفعيل التجربة المجانية"', callback)
        self.assertNotIn("تم تفعيل التجربة المجانية لمدة {days}", command)
        self.assertNotIn("'trial_activated', lang, \"✅ {days}\"", callback)

    def test_diagnostics_recognizes_legacy_and_current_trial_durations(self):
        source = (ROOT / "db_diagnostics.py").read_text(encoding="utf-8")
        self.assertIn("duration_days IN (20, 30)", source)
        self.assertIn("باقات تجريبية بسعر 0", source)

    def test_trial_build_patch_is_removed_from_build_and_ci(self):
        self.assertFalse((ROOT / "fix_trial_20days_v9740.py").exists())
        for path in ("Dockerfile", "render.yaml", ".github/workflows/ci.yml"):
            with self.subTest(path=path):
                self.assertNotIn(
                    "fix_trial_20days_v9740.py",
                    (ROOT / path).read_text(encoding="utf-8"),
                )


if __name__ == "__main__":
    unittest.main()
