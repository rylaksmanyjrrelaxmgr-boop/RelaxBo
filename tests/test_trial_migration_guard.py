import ast
import sqlite3
import unittest
from pathlib import Path


DATABASE_SOURCE = Path(__file__).resolve().parents[1] / "database.py"


def _sql_constant_with_prefix(prefix: str) -> str:
    tree = ast.parse(DATABASE_SOURCE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != "_execute_with_conn" or len(node.args) < 2:
            continue
        sql_node = node.args[1]
        if isinstance(sql_node, ast.Constant) and isinstance(sql_node.value, str):
            if sql_node.value.startswith(prefix):
                return sql_node.value
    raise AssertionError(f"SQL statement not found: {prefix}")


class TrialPlanMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.duration_sql = _sql_constant_with_prefix(
            "UPDATE plans SET duration_days = ?"
        )
        cls.description_sql = _sql_constant_with_prefix(
            "UPDATE plans SET description = ?"
        )

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute(
            """CREATE TABLE plans (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                price NUMERIC NOT NULL,
                duration_days INTEGER NOT NULL,
                description TEXT
            )"""
        )

    def tearDown(self):
        self.db.close()

    def _migrate(self):
        self.db.execute(self.duration_sql, (20, "تجربة"))
        self.db.execute(
            self.description_sql,
            ("تجربة مجانية", "تجربة", "تجربة مجانية 30 يوم"),
        )
        self.db.commit()

    def _row(self, row_id=1):
        return self.db.execute(
            "SELECT name, price, duration_days, description "
            "FROM plans WHERE id = ?",
            (row_id,),
        ).fetchone()

    def test_legacy_trial_is_migrated(self):
        self.db.execute(
            "INSERT INTO plans VALUES (1, ?, 0, 30, ?)",
            ("تجربة", "تجربة مجانية 30 يوم"),
        )
        self._migrate()
        self.assertEqual(
            self._row(),
            ("تجربة", 0, 20, "تجربة مجانية"),
        )

    def test_custom_trial_duration_is_preserved(self):
        self.db.execute(
            "INSERT INTO plans VALUES (1, ?, 0, 25, ?)",
            ("تجربة", "وصف مخصص"),
        )
        self._migrate()
        self.assertEqual(
            self._row(),
            ("تجربة", 0, 25, "وصف مخصص"),
        )

    def test_custom_description_is_preserved(self):
        self.db.execute(
            "INSERT INTO plans VALUES (1, ?, 0, 30, ?)",
            ("تجربة", "وصف كتبه المالك"),
        )
        self._migrate()
        self.assertEqual(
            self._row(),
            ("تجربة", 0, 20, "وصف كتبه المالك"),
        )

    def test_paid_plan_is_untouched(self):
        self.db.execute(
            "INSERT INTO plans VALUES (1, ?, 75, 30, ?)",
            ("شهر", "باقة 30 يوم"),
        )
        self._migrate()
        self.assertEqual(
            self._row(),
            ("شهر", 75, 30, "باقة 30 يوم"),
        )

    def test_bootstrap_does_not_overwrite_existing_plan_limits(self):
        tree = ast.parse(DATABASE_SOURCE.read_text(encoding="utf-8"))
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "_init_default_data"
        )
        sql_literals = [
            node.value
            for node in ast.walk(method)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        self.assertTrue(any(
            value.startswith("INSERT INTO plans") for value in sql_literals
        ))
        self.assertFalse(any(
            value.startswith("UPDATE plans SET max_channels")
            or value.startswith("UPDATE plans SET max_posts")
            for value in sql_literals
        ))

    def test_migration_is_idempotent(self):
        self.db.execute(
            "INSERT INTO plans VALUES (1, ?, 0, 30, ?)",
            ("تجربة", "تجربة مجانية 30 يوم"),
        )
        self._migrate()
        first = self._row()
        self._migrate()
        self.assertEqual(self._row(), first)


if __name__ == "__main__":
    unittest.main()
