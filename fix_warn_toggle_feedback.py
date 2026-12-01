#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_warn_toggle_feedback.py -- v5.7.52

Fixes warning toggle button:
  1. Adds confirmation toast after toggling
  2. User now sees: "✅ تم تفعيل التحذيرات" or "❌ تم تعطيل التحذيرات"

Problem: When user presses the toggle button, it updates the setting
but returns to the settings panel without telling the user whether
warnings are now ON or OFF.

Fix: After toggling, call _safe_answer() to show a toast notification.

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


def fix_toggle_handler():
    path = 'handlers/callback_security.py'
    content = _read(path)
    if 'warn_toggle_answered' in content:
        print('  SKIP: already fixed')
        return 0
    old = (
        '            new_val = 1 - _coerce_int(settings.get(\'warn_enabled\', 0))' + _NL +
        '            await DB.update_security_settings(chat_id, warn_enabled=new_val)' + _NL +
        '            await SecurityCallbacks._invalidate_security_settings_cache(' + _NL +
        '                chat_id)' + _NL +
        '            await SecurityCallbacks._refresh_security_view(' + _NL +
        '                query, context, chat_id, lang)'
    )
    new = (
        '            new_val = 1 - _coerce_int(settings.get(\'warn_enabled\', 0))' + _NL +
        '            await DB.update_security_settings(chat_id, warn_enabled=new_val)' + _NL +
        '            await SecurityCallbacks._invalidate_security_settings_cache(' + _NL +
        '                chat_id)' + _NL +
        '            # v5.7.52: Show confirmation toast' + _NL +
        '            try:' + _NL +
        '                if new_val:' + _NL +
        '                    await _safe_answer(query, "\u2705 \u062a\u0645 \u062a\u0641\u0639\u064a\u0644 \u0627\u0644\u062a\u062d\u0630\u064a\u0631\u0627\u062a")' + _NL +
        '                else:' + _NL +
        '                    await _safe_answer(query, "\u274c \u062a\u0645 \u062a\u0639\u0637\u064a\u0644 \u0627\u0644\u062a\u062d\u0630\u064a\u0631\u0627\u062a")' + _NL +
        '            except Exception:' + _NL +
        '                pass' + _NL +
        '            await SecurityCallbacks._refresh_security_view(' + _NL +
        '                query, context, chat_id, lang)'
    )
    if old in content:
        content = content.replace(old, new, 1)
        _write(path, content)
        print('  OK: added confirmation toast')
        return 1
    print('  WARN: pattern not found')
    return 0


def main():
    print('=' * 60)
    print('  fix_warn_toggle_feedback.py -- v5.7.52')
    print('=' * 60)
    print()
    fix_toggle_handler()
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
