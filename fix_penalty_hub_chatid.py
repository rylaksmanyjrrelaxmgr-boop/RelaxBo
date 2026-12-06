#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_hub_chatid.py -- v5.7.70

Fixes UnboundLocalError in sec_penalty_hub handler:
  cannot access local variable 'chat_id' where it is not associated with a value

CAUSE:
  fix_penalty_hub_v5769.py added the sec_penalty_hub handler but
  forgot to extract chat_id from callback data before using it.

  Broken code:
    if data.startswith("sec_penalty_hub:"):
        await SecurityCallbacks._show_penalty_hub(
            query, context, chat_id, lang)  # chat_id NOT defined!

FIX:
  Add chat_id extraction + auth check:
    if data.startswith("sec_penalty_hub:"):
        chat_id = _extract_chat_id(data)
        if chat_id is None: return await _invalid_data(...)
        if not await _require_sec_auth(...): return True
        await SecurityCallbacks._show_penalty_hub(
            query, context, chat_id, lang)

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


def fix_chatid():
    path = 'handlers/callback_security.py'
    content = _read(path)

    if 'penalty_hub_chatid_fixed' in content:
        print('  SKIP: already fixed')
        return 0

    old = (
        '        if data.startswith("sec_penalty_hub:"):' + _NL +
        '            await SecurityCallbacks._show_penalty_hub(' + _NL +
        '                query, context, chat_id, lang)' + _NL +
        '            return'
    )
    new = (
        '        if data.startswith("sec_penalty_hub:"):' + _NL +
        '            chat_id = _extract_chat_id(data)  # penalty_hub_chatid_fixed' + _NL +
        '            if chat_id is None:' + _NL +
        '                return await _invalid_data(query, context, lang)' + _NL +
        '            if not await _require_sec_auth(query, context, user_id,' + _NL +
        '                                            chat_id, lang):' + _NL +
        '                return True' + _NL +
        '            await SecurityCallbacks._show_penalty_hub(' + _NL +
        '                query, context, chat_id, lang)' + _NL +
        '            return'
    )

    if old in content:
        content = content.replace(old, new, 1)
        _write(path, content)
        print('  OK: added chat_id extraction')
        return 1

    print('  WARN: pattern not found')
    return 0


def main():
    print('=' * 60)
    print('  fix_penalty_hub_chatid.py -- v5.7.70')
    print('=' * 60)
    print()
    fix_chatid()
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
