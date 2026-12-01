#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_warn_toggle_v2.py -- v5.7.53

Improves warning toggle:
  1. After toggle: stays on warn section (not main panel)
  2. Title shows status: "⚠️ إدارة التحذيرات | ✅ مفعّل" or "❌ معطل"
  3. Button text dynamic: "✅ التحذيرات: مفعّل" or "❌ التحذيرات: معطل"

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
    if 'warn_toggle_rerender' in content:
        print('  SKIP: v2 already applied')
        return 0
    old = (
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
    new = _NL.join([
        '            new_val = 1 - _coerce_int(settings.get(\'warn_enabled\', 0))',
        '            await DB.update_security_settings(chat_id, warn_enabled=new_val)',
        '            await SecurityCallbacks._invalidate_security_settings_cache(',
        '                chat_id)',
        '            # v5.7.53 warn_toggle_rerender: stay on warn section with status',
        '            try:',
        '                if new_val:',
        '                    await _safe_answer(query, "\u2705 \u062a\u0645 \u062a\u0641\u0639\u064a\u0644 \u0627\u0644\u062a\u062d\u0630\u064a\u0631\u0627\u062a")',
        '                else:',
        '                    await _safe_answer(query, "\u274c \u062a\u0645 \u062a\u0639\u0637\u064a\u0644 \u0627\u0644\u062a\u062d\u0630\u064a\u0631\u0627\u062a")',
        '            except Exception:',
        '                pass',
        '            # Re-render warn section with status (not main panel)',
        '            settings = (await SecurityCallbacks.',
        '                        _get_security_settings_cached(chat_id))',
        '            _we = _coerce_int(settings.get(\'warn_enabled\', 0))',
        '            _status = ("\u2705 \u0645\u0641\u0639\u0651\u0644" if _we',
        '                       else "\u274c \u0645\u0639\u0637\u0651\u0644")',
        '            _toggle_text = ("\u2705 \u0627\u0644\u062a\u062d\u0630\u064a\u0631\u0627\u062a: \u0645\u0641\u0639\u0651\u0644" if _we',
        '                            else "\u274c \u0627\u0644\u062a\u062d\u0630\u064a\u0631\u0627\u062a: \u0645\u0639\u0637\u0651\u0644")',
        '            _title = await _trans(\'warnings_management\', lang, "\u26a0\ufe0f")',
        '            _title = f"{_title}\n\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n\U0001f4cc \u0627\u0644\u062d\u0627\u0644\u0629: {_status}"',
        '            _kb = InlineKeyboardMarkup([',
        '                [InlineKeyboardButton(_toggle_text,',
        '                    callback_data=f"sec_warn_toggle:{chat_id}")],',
        '                [InlineKeyboardButton(await _trans(\'warn_count_btn\',',
        '                    lang, "\U0001f522"), callback_data=f"sec_warn_count:{chat_id}")],',
        '                [InlineKeyboardButton(await _trans(\'warn_penalty_btn\',',
        '                    lang, "\u2696\ufe0f"),',
        '                    callback_data=f"sec_warn_penalty:{chat_id}")],',
        '                [InlineKeyboardButton(await _trans(',
        '                    \'warn_penalty_duration_btn\', lang, "\u23f1\ufe0f"),',
        '                    callback_data=f"sec_warn_penalty_duration:{chat_id}")],',
        '                [InlineKeyboardButton(',
        '                    KeyboardFactory.get_text("back", lang),',
        '                    callback_data=f"{CB.GRP_SET}:{chat_id}")]])',
        '            await _safe_edit(query, _title,',
        '                reply_markup=_kb, bot=context.bot)',
    ])
    if old in content:
        content = content.replace(old, new, 1)
        _write(path, content)
        print('  OK: toggle now re-renders warn section with status')
        return 1
    old2 = (
        '            new_val = 1 - _coerce_int(settings.get(\'warn_enabled\', 0))' + _NL +
        '            await DB.update_security_settings(chat_id, warn_enabled=new_val)' + _NL +
        '            await SecurityCallbacks._invalidate_security_settings_cache(' + _NL +
        '                chat_id)' + _NL +
        '            await SecurityCallbacks._refresh_security_view(' + _NL +
        '                query, context, chat_id, lang)'
    )
    if old2 in content:
        content = content.replace(old2, new, 1)
        _write(path, content)
        print('  OK: toggle now re-renders warn section with status (no v5.7.52)')
        return 1
    print('  WARN: toggle handler pattern not found')
    return 0


def main():
    print('=' * 60)
    print('  fix_warn_toggle_v2.py -- v5.7.53')
    print('=' * 60)
    print()
    changes = fix_toggle_handler()
    print()
    print('--- Syntax verification ---')
    import ast
    try:
        with open(os.path.join(_BASE_DIR, 'handlers/callback_security.py')) as f:
            ast.parse(f.read())
        print('OK: syntax OK')
    except SyntaxError as e:
        print(f'ERROR: SYNTAX ERROR line {e.lineno}: {e.msg}')
    if changes > 0:
        print('\nOK: Warning toggle improved.')
    else:
        print('\nSKIP: No changes needed.')
    print('=' * 60)


if __name__ == '__main__':
    main()
