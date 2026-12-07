#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_feedback_v2.py -- v5.7.78

Fixes remaining penalty _refresh_security_view calls with 16-space
indentation (inside if/else blocks).

Replaces 5 more calls with toast + penalty hub.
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


def fix_remaining():
    path = 'handlers/callback_security.py'
    content = _read(path)

    if 'penalty_feedback_v2_fixed' in content:
        print('  SKIP: already fixed')
        return 0

    old = (
        '                await SecurityCallbacks._refresh_security_view(' + _NL +
        '                    query, context, chat_id, lang)'
    )
    new = (
        '                # v5.7.78: toast + return to penalty hub' + _NL +
        '                try:' + _NL +
        '                    await _safe_answer(query, "\u2705 \u062a\u0645 \u0627\u0644\u062a\u062d\u062f\u064a\u062b")' + _NL +
        '                except Exception:' + _NL +
        '                    pass' + _NL +
        '                await SecurityCallbacks._show_penalty_hub(' + _NL +
        '                    query, context, chat_id, lang)'
    )

    count = content.count(old)
    if count > 0:
        content = content.replace(old, new)
        content = '# penalty_feedback_v2_fixed\n' + content
        _write(path, content)
        print(f'  OK: replaced {count} calls')
        return count

    print('  WARN: pattern not found')
    return 0


def main():
    print('=' * 60)
    print('  fix_penalty_feedback_v2.py -- v5.7.78')
    print('=' * 60)
    print()
    fix_remaining()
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
