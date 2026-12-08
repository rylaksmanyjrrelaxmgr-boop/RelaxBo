#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_default_mute.py -- v5.7.81

Fixes penalties not being applied.

CAUSE:
  _resolve_penalty() uses settings.get('auto_penalty', 'none')
  as fallback. When the setting is missing from the settings dict,
  it defaults to 'none' which DISABLES the penalty.

  Even though v5.7.75 changed DB defaults and v5.7.76 migrated
  existing chats, the CODE fallback was still 'none'.

FIX:
  Change all fallbacks from 'none' to 'mute':
  - auto_penalty: 'none' → 'mute' (3 places)
  - delete_penalty: 'none' → 'mute' (1 place)
  - _FLOOD_DEFAULT_PENALTY: 'none' → 'mute' (if applicable)

  Now even if settings are missing, penalty defaults to mute.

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


def fix_defaults():
    path = 'handlers/handlers_message.py'
    content = _read(path)

    if 'penalty_default_mute_fixed' in content:
        print('  SKIP: already fixed')
        return 0

    changes = 0

    old1 = "settings.get('auto_penalty', 'none')"
    new1 = "settings.get('auto_penalty', 'mute')"
    count = content.count(old1)
    if count > 0:
        content = content.replace(old1, new1)
        changes += count
        print(f'  OK: auto_penalty: none->mute ({count})')

    old4 = "settings.get('delete_penalty', 'none')"
    new4 = "settings.get('delete_penalty', 'mute')"
    count = content.count(old4)
    if count > 0:
        content = content.replace(old4, new4)
        changes += count
        print(f'  OK: delete_penalty: none->mute ({count})')

    import re
    m = re.search(r"_FLOOD_DEFAULT_PENALTY\s*=\s*['\"](\w+)['\"]", content)
    if m and m.group(1) == 'none':
        content = content.replace("_FLOOD_DEFAULT_PENALTY = 'none'", "_FLOOD_DEFAULT_PENALTY = 'mute'", 1)
        changes += 1
        print('  OK: _FLOOD_DEFAULT_PENALTY: none->mute')

    if changes > 0:
        content = '# penalty_default_mute_fixed\n' + content
        _write(path, content)

    return changes


def main():
    print('=' * 60)
    print('  fix_penalty_default_mute.py -- v5.7.81')
    print('=' * 60)
    print()
    fix_defaults()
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
