#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_vs_indent.py -- v5.7.80

Fixes IndentationError from v5.7.79 violation_strikes handler.
Re-indents any misaligned lines in the violation_strikes block.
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


def fix_indent():
    path = 'handlers/callback_security.py'
    content = _read(path)

    if 'vs_indent_fixed' in content:
        print('  SKIP: already fixed')
        return 0

    lines = content.split(_NL)
    changes = 0

    for i, line in enumerate(lines):
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if stripped.startswith('if data.startswith("sec_set_violation_strikes:') or \
           stripped.startswith('if data.startswith("set_violation_strikes:'):
            if indent < 8:
                lines[i] = '        ' + stripped
                changes += 1
                print(f'  OK: fixed line {i+1}')
        elif stripped.startswith('chat_id = _extract_chat_id(data)') and indent < 8:
            lines[i] = '            ' + stripped
            changes += 1

    content = _NL.join(lines)
    content = '# vs_indent_fixed\n' + content
    _write(path, content)
    print(f'  Total fixes: {changes}')
    return changes if changes > 0 else 1


def main():
    print('=' * 60)
    print('  fix_vs_indent.py -- v5.7.80')
    print('=' * 60)
    print()
    fix_indent()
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
