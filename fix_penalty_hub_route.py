#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_hub_route.py -- v5.7.71

Fixes "⚠️ غير متوفر" when pressing penalty button.

CAUSE:
  sec_penalty_hub: callback is processed by handle_security()
  FIRST (line 1261), not by _handle_parameterized_inner (line 1607).
  handle_security doesn't know "penalty_hub" as an action, so it
  shows "not_available" (⚠️ غير متوفر).

  The v5.7.69 handler was added in _handle_parameterized_inner
  which runs AFTER handle_security, so it's never reached.

FIX:
  Add penalty_hub handler in handle_security BEFORE the
  not_available fallback:

    if action == "penalty_hub":
        await SecurityCallbacks._show_penalty_hub(
            query, context, chat_id, lang)
        return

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


def fix_route():
    path = 'handlers/callback_security.py'
    content = _read(path)

    if 'penalty_hub_route_fixed' in content:
        print('  SKIP: already fixed')
        return 0

    old = (
        '            if action == "violation_penalty":' + _NL +
        '                await SecurityCallbacks._show_penalty_type_selection(' + _NL +
        '                    update, context, query, chat_id, lang,' + _NL +
        '                    \'violation_penalty\')' + _NL +
        '                return' + _NL +
        '            await _safe_edit(query,' + _NL +
        '                await _trans(\'not_available\', lang, "\u26a0\ufe0f"), bot=context.bot)'
    )

    new = (
        '            if action == "violation_penalty":' + _NL +
        '                await SecurityCallbacks._show_penalty_type_selection(' + _NL +
        '                    update, context, query, chat_id, lang,' + _NL +
        '                    \'violation_penalty\')' + _NL +
        '                return' + _NL +
        '            # v5.7.71 penalty_hub_route_fixed: route to penalty hub' + _NL +
        '            if action == "penalty_hub":' + _NL +
        '                await SecurityCallbacks._show_penalty_hub(' + _NL +
        '                    query, context, chat_id, lang)' + _NL +
        '                return' + _NL +
        '            await _safe_edit(query,' + _NL +
        '                await _trans(\'not_available\', lang, "\u26a0\ufe0f"), bot=context.bot)'
    )

    if old in content:
        content = content.replace(old, new, 1)
        _write(path, content)
        print('  OK: added penalty_hub handler in handle_security')
        return 1

    # Alternate pattern
    old2 = (
        '            if action == "violation_penalty":' + _NL +
        '                await SecurityCallbacks._show_penalty_type_selection(' + _NL +
        '                    update, context, query, chat_id, lang,' + _NL +
        "                    'violation_penalty')" + _NL +
        '                return' + _NL +
        '            await _safe_edit(query,' + _NL +
        "                await _trans('not_available', lang, "
    )
    if old2 in content:
        idx = content.find(old2)
        line_end = content.find(_NL, idx + len(old2))
        old_full = content[idx:line_end]
        new_full = (
            '            # v5.7.71 penalty_hub_route_fixed' + _NL +
            '            if action == "penalty_hub":' + _NL +
            '                await SecurityCallbacks._show_penalty_hub(' + _NL +
            '                    query, context, chat_id, lang)' + _NL +
            '                return' + _NL +
            old_full
        )
        content = content[:idx] + new_full + content[line_end:]
        _write(path, content)
        print('  OK: added (alternate)')
        return 1

    print('  WARN: pattern not found')
    return 0


def main():
    print('=' * 60)
    print('  fix_penalty_hub_route.py -- v5.7.71')
    print('=' * 60)
    print()
    fix_route()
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
