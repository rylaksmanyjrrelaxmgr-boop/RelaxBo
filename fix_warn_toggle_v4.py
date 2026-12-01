#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_warn_toggle_v4.py -- v5.7.55

Fixes parenthesis mismatch from v5.7.54:
  SyntaxError: closing parenthesis ']' does not match opening parenthesis '('

CAUSE:
  v3 fix_warn_toggle_v3.py wrote _trans() calls without closing ')':
    [InlineKeyboardButton(await _trans('warn_penalty_btn',
        lang, "⚖️",                    <- missing )
        callback_data=f"sec_warn_penalty:{chat_id}")],

FIX:
  Adds missing ')' to two _trans() calls:
    lang, "⚖️",     ->  lang, "⚖️"),
    lang, "⏱️",     ->  lang, "⏱️"),

  Uses chr() to build search patterns (avoids escaping issues).
"""
import os

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _read(path):
    with open(os.path.join(_BASE_DIR, path), 'r', encoding='utf-8') as f:
        return f.read()


def _write(path, content):
    with open(os.path.join(_BASE_DIR, path), 'w', encoding='utf-8') as f:
        f.write(content)


def fix_parenthesis():
    path = 'handlers/callback_security.py'
    content = _read(path)
    changes = 0

    # Pattern 1: warn_penalty_btn
    scale = chr(0x2696) + chr(0xFE0F)
    old1 = 'lang, "' + scale + '",'
    new1 = 'lang, "' + scale + '"),'
    if old1 in content:
        content = content.replace(old1, new1, 1)
        changes += 1
        print('  OK: fixed warn_penalty_btn')
    else:
        old1b = 'lang, "' + chr(0x2696) + '",'
        new1b = 'lang, "' + chr(0x2696) + '"),'
        if old1b in content:
            content = content.replace(old1b, new1b, 1)
            changes += 1
            print('  OK: fixed warn_penalty_btn (base)')

    # Pattern 2: warn_penalty_duration_btn
    timer = chr(0x23F1) + chr(0xFE0F)
    old2 = 'lang, "' + timer + '",'
    new2 = 'lang, "' + timer + '"),'
    if old2 in content:
        content = content.replace(old2, new2, 1)
        changes += 1
        print('  OK: fixed warn_penalty_duration_btn')
    else:
        old2b = 'lang, "' + chr(0x23F1) + '",'
        new2b = 'lang, "' + chr(0x23F1) + '"),'
        if old2b in content:
            content = content.replace(old2b, new2b, 1)
            changes += 1
            print('  OK: fixed warn_penalty_duration_btn (base)')

    # Try escape sequence versions
    if changes == 0:
        for old, new in [
            ('lang, "\\u2696\\ufe0f",', 'lang, "\\u2696\\ufe0f"),'),
            ('lang, "\\u23f1\\ufe0f",', 'lang, "\\u23f1\\ufe0f"),'),
        ]:
            if old in content:
                content = content.replace(old, new, 1)
                changes += 1
                print(f'  OK: fixed (escape seq)')

    if changes > 0:
        _write(path, content)
    return changes


def main():
    print('=' * 60)
    print('  fix_warn_toggle_v4.py -- v5.7.55')
    print('=' * 60)
    print()
    fix_parenthesis()
    print()
    print('--- Syntax verification ---')
    import ast
    try:
        with open(os.path.join(_BASE_DIR, 'handlers/callback_security.py')) as f:
            ast.parse(f.read())
        print('OK: syntax OK')
    except SyntaxError as e:
        print(f'ERROR: SYNTAX ERROR line {e.lineno}: {e.msg}')
    print('=' * 60)


if __name__ == '__main__':
    main()
