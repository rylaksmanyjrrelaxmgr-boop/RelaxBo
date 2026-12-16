"""Guard the migration utility against cascading into unselected tables."""
import ast
from pathlib import Path
import unittest


SOURCE = (Path(__file__).resolve().parents[1]
          / "migrate_sqlite_to_postgres.py")


def _load_sql_builder():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    wanted = {"q", "build_truncate_sql"}
    nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    import re
    namespace = {"re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]),
                 str(SOURCE), "exec"), namespace)
    return namespace["build_truncate_sql"]


class MigrationTruncateSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_sql = staticmethod(_load_sql_builder())

    def test_truncate_is_limited_to_selected_tables_without_cascade(self):
        sql = self.build_sql(["users", "posts"])
        self.assertEqual(sql, "TRUNCATE TABLE users, posts;")
        self.assertNotIn("CASCADE", sql.upper())

    def test_identifiers_are_quoted_and_duplicate_names_removed(self):
        sql = self.build_sql(["user data", "user data", 'odd"name'])
        self.assertEqual(
            sql, 'TRUNCATE TABLE "user data", "odd""name";')

    def test_empty_selection_does_not_issue_truncate(self):
        self.assertIsNone(self.build_sql([]))

    def test_truncate_and_copy_commit_only_after_all_batches(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        copy_fn = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "copy_table")
        guarded_batch_commit = any(
            isinstance(node, ast.If)
            and ast.unparse(node.test) == "not self.args.truncate"
            and any(
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "commit"
                for stmt in node.body for child in ast.walk(stmt))
            for node in ast.walk(copy_fn))
        self.assertTrue(guarded_batch_commit)

        run_fn = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "run")
        copy_loop = next(
            i for i, node in enumerate(run_fn.body)
            if isinstance(node, ast.For)
            and any(
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "copy_table"
                for stmt in node.body for child in ast.walk(stmt)))
        final_commit = next(
            i for i, node in enumerate(run_fn.body)
            if isinstance(node, ast.If)
            and ast.unparse(node.test) == "self.args.truncate"
            and any(
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "commit"
                for stmt in node.body for child in ast.walk(stmt)))
        self.assertGreater(final_commit, copy_loop)


if __name__ == "__main__":
    unittest.main()
