"""Guard the migration utility against cascading into unselected tables."""
import ast
from pathlib import Path
import unittest


SOURCE = (Path(__file__).resolve().parents[1]
          / "migrate_sqlite_to_postgres.py")


def _load_sql_builder():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    wanted = {"q", "build_truncate_sql", "build_drop_sql"}
    nodes = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    import re
    namespace = {"re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]),
                 str(SOURCE), "exec"), namespace)
    return namespace["build_truncate_sql"], namespace["build_drop_sql"]


class MigrationTruncateSafetyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_sql, cls.build_drop_sql = _load_sql_builder()
        cls.build_sql = staticmethod(cls.build_sql)
        cls.build_drop_sql = staticmethod(cls.build_drop_sql)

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

    def test_drop_is_non_cascading_and_limited_to_named_tables(self):
        sql = self.build_drop_sql(["users", "posts", "users"])
        self.assertEqual(sql, "DROP TABLE IF EXISTS users, posts;")
        self.assertNotIn("CASCADE", sql.upper())

    def test_drop_quotes_identifiers_and_empty_selection_is_noop(self):
        self.assertEqual(
            self.build_drop_sql(["user data", 'odd"name']),
            'DROP TABLE IF EXISTS "user data", "odd""name";')
        self.assertIsNone(self.build_drop_sql([]))

    def test_create_tables_uses_single_non_cascading_drop_statement(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "create_tables")
        calls = [
            ast.unparse(node)
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "build_drop_sql"
        ]
        self.assertEqual(len(calls), 1)
        self.assertNotIn("CASCADE", ast.unparse(method).upper())

    def test_drop_and_all_schema_creation_share_one_transaction(self):
        tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "create_tables")
        transaction = next(
            node for node in method.body
            if isinstance(node, ast.Try))
        ddl_loop = next(
            i for i, node in enumerate(transaction.body)
            if isinstance(node, ast.For)
            and any(
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "execute"
                for stmt in node.body for child in ast.walk(stmt)))
        commits = [
            i for i, node in enumerate(transaction.body)
            if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "commit"
        ]
        self.assertEqual(len(commits), 1)
        self.assertGreater(commits[0], ddl_loop)
        self.assertTrue(any(
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Attribute)
            and node.value.func.attr == "rollback"
            for node in transaction.handlers[0].body))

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
