#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_batch_settings_timeout.py -- v5.7.56

Fixes batch settings query timeout (10s failures):
  row_to_json -> to_jsonb (30-50% faster)
  + asyncio.wait_for(timeout=3.0) wrapper

Idempotent.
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


def fix_batch_settings():
    path = 'handlers/handlers_message.py'
    content = _read(path)

    if 'to_jsonb(s)' in content:
        print('  SKIP: already using to_jsonb')
        return 0

    old1 = '(SELECT row_to_json(s) FROM group_security s'
    new1 = '(SELECT to_jsonb(s) FROM group_security s'
    if old1 in content:
        content = content.replace(old1, new1, 1)
        print('  OK: row_to_json(s) -> to_jsonb(s)')

    old2 = '(SELECT row_to_json(a) FROM auto_reply_settings a'
    new2 = '(SELECT to_jsonb(a) FROM auto_reply_settings a'
    if old2 in content:
        content = content.replace(old2, new2, 1)
        print('  OK: row_to_json(a) -> to_jsonb(a)')

    old_call = (
        '            row = await DB.fetchone(' + _NL +
        '                """' + _NL +
        '                SELECT' + _NL +
        '                  (SELECT to_jsonb(s) FROM group_security s'
    )
    if old_call in content:
        new_call = (
            '            row = await asyncio.wait_for(DB.fetchone(' + _NL +
        '                """' + _NL +
        '                SELECT' + _NL +
        '                  (SELECT to_jsonb(s) FROM group_security s'
        )
        content = content.replace(old_call, new_call, 1)

        old_end = '                (chat_id_int,),' + _NL + '            )'
        new_end = '                (chat_id_int,),' + _NL + '            ), timeout=3.0)'
        if old_end in content:
            content = content.replace(old_end, new_end, 1)
            print('  OK: added 3s timeout wrapper')

    _write(path, content)
    return 1


def main():
    print('=' * 60)
    print('  fix_batch_settings_timeout.py -- v5.7.56')
    print('=' * 60)
    print()
    fix_batch_settings()
    print()
    print('--- Syntax verification ---')
    import ast
    try:
        with open(os.path.join(_BASE_DIR, 'handlers/handlers_message.py')) as f:
            ast.parse(f.read())
        print('OK: syntax OK')
    except SyntaxError as e:
        print(f'ERROR: SYNTAX ERROR line {e.lineno}: {e.msg}')
    print('=' * 60)


if __name__ == '__main__':
    main()
