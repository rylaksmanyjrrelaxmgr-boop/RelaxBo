#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_set_duration_feedback.py -- v5.7.72

Fixes duration selection: after choosing duration (e.g. 1 hour),
returns to main settings instead of showing confirmation.

CAUSE:
  set_duration handler calls _refresh_security_view which goes
  back to the main security panel.

FIX:
  1. Show toast: "✅ تم تحديد المدة: 1 ساعة"
  2. Return to _show_penalty_hub (not main panel)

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


def fix_set_duration():
    path = 'handlers/callback_security.py'
    content = _read(path)

    if 'set_duration_feedback_fixed' in content:
        print('  SKIP: already fixed')
        return 0

    old = (
        '            await DB.update_security_settings(chat_id, **{col: duration})' + _NL +
        '            await SecurityCallbacks._invalidate_security_settings_cache(' + _NL +
        '                chat_id)' + _NL +
        '            await SecurityCallbacks._refresh_security_view(' + _NL +
        '                query, context, chat_id, lang)' + _NL +
        '            return True'
    )

    new = (
        '            await DB.update_security_settings(chat_id, **{col: duration})' + _NL +
        '            await SecurityCallbacks._invalidate_security_settings_cache(' + _NL +
        '                chat_id)' + _NL +
        '            # v5.7.72 set_duration_feedback_fixed: toast + return to hub' + _NL +
        '            try:' + _NL +
        '                if duration == 0:' + _NL +
        '                    await _safe_answer(query, "\u2705 \u062a\u0645 \u062a\u062d\u062f\u064a\u062f \u0627\u0644\u0645\u062f\u0629: \u062f\u0627\u0626\u0645")' + _NL +
        '                elif duration >= 86400:' + _NL +
        '                    await _safe_answer(query, f"\u2705 \u062a\u0645 \u062a\u062d\u062f\u064a\u062f \u0627\u0644\u0645\u062f\u0629: {duration // 86400} \u064a\u0648\u0645")' + _NL +
        '                elif duration >= 3600:' + _NL +
        '                    await _safe_answer(query, f"\u2705 \u062a\u0645 \u062a\u062d\u062f\u064a\u062f \u0627\u0644\u0645\u062f\u0629: {duration // 3600} \u0633\u0627\u0639\u0629")' + _NL +
        '                elif duration >= 60:' + _NL +
        '                    await _safe_answer(query, f"\u2705 \u062a\u0645 \u062a\u062d\u062f\u064a\u062f \u0627\u0644\u0645\u062f\u0629: {duration // 60} \u062f\u0642\u064a\u0642\u0629")' + _NL +
        '                else:' + _NL +
        '                    await _safe_answer(query, "\u2705 \u062a\u0645 \u062a\u062d\u062f\u064a\u062f \u0627\u0644\u0645\u062f\u0629")' + _NL +
        '            except Exception:' + _NL +
        '                pass' + _NL +
        '            await SecurityCallbacks._show_penalty_hub(' + _NL +
        '                query, context, chat_id, lang)' + _NL +
        '            return True'
    )

    if old in content:
        content = content.replace(old, new, 1)
        _write(path, content)
        print('  OK: set_duration now shows toast + returns to penalty hub')
        return 1

    print('  WARN: pattern not found')
    return 0


def main():
    print('=' * 60)
    print('  fix_set_duration_feedback.py -- v5.7.72')
    print('=' * 60)
    print()
    fix_set_duration()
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
