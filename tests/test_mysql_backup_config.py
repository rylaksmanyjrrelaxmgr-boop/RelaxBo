"""Regression tests for MySQL backup URL parsing and option-file escaping."""
import unittest

from database_backup import _mysql_option_value, _parse_mysql_database_url


class MySQLBackupConfigTests(unittest.TestCase):
    def test_percent_encoded_credentials_and_ipv6_are_parsed(self):
        self.assertEqual(
            _parse_mysql_database_url(
                "mysql+asyncmy://relax%40user:p%40ss%3Aword@[2001:db8::1]/relax%20db"),
            ("relax@user", "p@ss:word", "2001:db8::1", 3306, "relax db"),
        )

    def test_option_file_values_are_quoted_and_escaped(self):
        self.assertEqual(
            _mysql_option_value('p"ass\\word'),
            '"p\\"ass\\\\\\\\word"',
        )

    def test_control_characters_are_rejected(self):
        with self.assertRaises(ValueError):
            _parse_mysql_database_url(
                "mysql://bot:bad%0Ainjected@db.example/relax")


if __name__ == "__main__":
    unittest.main()
