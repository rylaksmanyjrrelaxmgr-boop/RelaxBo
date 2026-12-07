#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_all_penalty_feedback.py -- v5.7.77

All penalty selections now show ✅ toast + return to penalty hub
instead of going back to main security panel.

Replaces _refresh_security_view with:
  1. _safe_answer(query, "✅ تم التحديث")
  2. _show_penalty_hub(query, context, chat_id, lang)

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

_FEEDBACK = (
    '            # v5.7.77: toast + return to penalty hub' + _NL +
    '            try:' + _NL +
    '                await _safe_answer(query, "\u2705 \u062a\u0645 \u0627\u0644\u062a\u062d\u062f\u064a\u062b")' + _NL +
    '            except Exception:' + _NL +
    '                pass' + _NL +
    '            await SecurityCallbacks._show_penalty_hub(' + _NL +
    '                query, context, chat_id, lang)'
)


def fix_all():
    path = 'handlers/callback_security.py'
    content = _read(path)

    if 'all_penalty_feedback_fixed' in content:
        print('  SKIP: already fixed')
        return 0

    changes = 0

    old_refresh = (
        '            await SecurityCallbacks._refresh_security_view(' + _NL +
        '                query, context, chat_id, lang)'
    )

    count = content.count(old_refresh)
    if count > 0:
        content = content.replace(old_refresh, _FEEDBACK)
        changes += count
        print(f'  OK: replaced {count} _refresh_security_view calls')

    old_sched = (
        '        _schedule_task(' + _NL +
        '            SecurityCallbacks._refresh_security_view(' + _NL +
        '                query, context, chat_id, lang)' + _NL +
        '        )'
    )
    new_sched = (
        '        try:' + _NL +
        '            await _safe_answer(query, "\u2705 \u062a\u0645 \u0627\u0644\u062a\u0637\u0628\u064a\u0642")' + _NL +
        '        except Exception:' + _NL +
        '            pass' + _NL +
        '        await SecurityCallbacks._show_penalty_hub(' + _NL +
        '            query, context, chat_id, lang)'
    )
    if old_sched in content:
        content = content.replace(old_sched, new_sched, 1)
        changes += 1
        print('  OK: fixed scheduled refresh')

    if changes > 0:
        content = '# all_penalty_feedback_fixed\n' + content
        _write(path, content)

    return changes


def main():
    print('=' * 60)
    print('  fix_all_penalty_feedback.py -- v5.7.77')
    print('=' * 60)
    print()
    changes = fix_all()
    print()
    print('--- Syntax verification ---')
    import ast
    try:
        with open(os.path.join(_BASE_DIR, 'handlers/callback_security.py')) as f:
            ast.parse(f.read())
        print('OK: syntax OK')
    except SyntaxError as e:
        print(f'ERROR: SYNTAX ERROR line {e.lineno}: {e.msg}')
    if changes:
        print(f'\nOK: {changes} fixes applied.')
    else:
        print('\nSKIP: No changes needed.')
    print('=' * 60)


if __name__ == '__main__':
    main()
