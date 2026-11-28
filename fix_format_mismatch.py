#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_format_mismatch.py -- v5.7.42

Fixes .format() calls where {} placeholder count > argument count.
Caused by fix_sql_injection.py converting multi-line f-strings
where the same variable appears multiple times.

Fix: Use named placeholders instead of positional.
"""
import os

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _read(path):
    with open(os.path.join(_BASE_DIR, path), 'r', encoding='utf-8') as f:
        return f.read()


def _write(path, content):
    with open(os.path.join(_BASE_DIR, path), 'w', encoding='utf-8') as f:
        f.write(content)


_NL = chr(10)


def fix_database_settings():
    path = 'database_settings.py'
    content = _read(path)
    changes = 0

    old_pg = (
        '                    "INSERT INTO settings ({}, {}) "' + _NL +
        '                    "VALUES (?, ?) "' + _NL +
        '                    "ON CONFLICT ({}) DO UPDATE "' + _NL +
        '                    "SET {} = EXCLUDED.{}".format(key_col, value_col)'
    )
    new_pg = (
        '                    "INSERT INTO settings ({k}, {v}) "' + _NL +
        '                    "VALUES (?, ?) "' + _NL +
        '                    "ON CONFLICT ({k}) DO UPDATE "' + _NL +
        '                    "SET {k} = EXCLUDED.{v}".format(k=key_col, v=value_col)'
    )
    if old_pg in content:
        content = content.replace(old_pg, new_pg, 1)
        changes += 1
        print('  OK: fixed PostgreSQL UPSERT (5 placeholders -> named)')

    old_my = (
        '                    "INSERT INTO settings ({}, {}) "' + _NL +
        '                    "VALUES (?, ?) "' + _NL +
        '                    "ON DUPLICATE KEY UPDATE "' + _NL +
        '                    "{} = VALUES({})".format(key_col, value_col)'
    )
    new_my = (
        '                    "INSERT INTO settings ({k}, {v}) "' + _NL +
        '                    "VALUES (?, ?) "' + _NL +
        '                    "ON DUPLICATE KEY UPDATE "' + _NL +
        '                    "{k} = VALUES({v})".format(k=key_col, v=value_col)'
    )
    if old_my in content:
        content = content.replace(old_my, new_my, 1)
        changes += 1
        print('  OK: fixed MySQL UPSERT (4 placeholders -> named)')

    if changes > 0:
        _write(path, content)
    return changes


def fix_utils_chat_migrated():
    path = 'utils.py'
    content = _read(path)
    old = '"UPDATE {} SET {} = ? WHERE {} = ?".format(_validate_col(table), _validate_col(column))'
    new = '"UPDATE {t} SET {c} = ? WHERE {c} = ?".format(t=_validate_col(table), c=_validate_col(column))'
    if old in content:
        content = content.replace(old, new, 1)
        _write(path, content)
        print('  OK: fixed UPDATE query (3 placeholders -> named)')
        return 1
    return 0


def main():
    print('=' * 60)
    print('  fix_format_mismatch.py -- v5.7.42')
    print('=' * 60)
    any_change = False
    print(_NL + 'database_settings.py:')
    if fix_database_settings() > 0:
        any_change = True
    print(_NL + 'utils.py:')
    if fix_utils_chat_migrated() > 0:
        any_change = True
    print(_NL + '--- Syntax verification ---')
    import ast
    for filepath in ['database_settings.py', 'utils.py']:
        try:
            with open(os.path.join(_BASE_DIR, filepath)) as f:
                ast.parse(f.read())
            print(f'OK: {filepath}: syntax OK')
        except SyntaxError as e:
            print(f'ERROR: {filepath}: SYNTAX ERROR line {e.lineno}: {e.msg}')
    if any_change:
        print(f'{_NL}OK: Format mismatches fixed.')
    else:
        print(f'{_NL}SKIP: No changes needed.')
    print('=' * 60)


if __name__ == '__main__':
    main()
