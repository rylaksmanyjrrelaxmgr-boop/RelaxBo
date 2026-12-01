#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_warn_toggle_v3.py -- v5.7.54

Fixes SyntaxError from v5.7.53 (unterminated f-string literal).

PROBLEM:
  v5.7.53 used f-string with \n:
    _title = f"{_title}\n\u2501...\n\U0001f4cc ...{_status}"

  The \n in the fix script became actual newline when written to
  the output file, causing:
    SyntaxError: unterminated f-string literal

FIX:
  Replace the entire v5.7.53 block with string concatenation:
    _title = _wm + chr(10) + _sep + chr(10) + "..." + _status

  Uses chr(10) for newlines instead of \n escape — no escaping issues.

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


def fix_syntax_error():
    path = 'handlers/callback_security.py'
    content = _read(path)

    if 'warn_toggle_rerender_v3' in content:
        print('  SKIP: v3 already applied')
        return 0

    marker = '# v5.7.53 warn_toggle_rerender'
    start = content.find(marker)
    if start < 0:
        print('  INFO: v5.7.53 block not found')
        return 0

    safe_edit_marker = 'await _safe_edit(query, _title,'
    end_idx = content.find(safe_edit_marker, start)
    if end_idx < 0:
        print('  WARN: cannot find _safe_edit')
        return 0

    line_end = content.find(_NL, end_idx)
    next_line = content.find(_NL, line_end + 1)
    if next_line < 0:
        next_line = line_end

    fixed_lines = [
        '            # v5.7.54 warn_toggle_rerender v3: stay on warn section with status',
        '            try:',
        '                if new_val:',
        '                    await _safe_answer(query, "\u2705 \u062a\u0645 \u062a\u0641\u0639\u064a\u0644 \u0627\u0644\u062a\u062d\u0630\u064a\u0631\u0627\u062a")',
        '                else:',
        '                    await _safe_answer(query, "\u274c \u062a\u0645 \u062a\u0639\u0637\u064a\u0644 \u0627\u0644\u062a\u062d\u0630\u064a\u0631\u0627\u062a")',
        '            except Exception:',
        '                pass',
        '            settings = (await SecurityCallbacks.',
        '                        _get_security_settings_cached(chat_id))',
        '            _we = _coerce_int(settings.get(\'warn_enabled\', 0))',
        '            _status = ("\u2705 \u0645\u0641\u0639\u0651\u0644" if _we',
        '                       else "\u274c \u0645\u0639\u0637\u0651\u0644")',
        '            _toggle_text = ("\u2705 \u0627\u0644\u062a\u062d\u0630\u064a\u0631\u0627\u062a: \u0645\u0641\u0639\u0651\u0644" if _we',
        '                            else "\u274c \u0627\u0644\u062a\u062d\u0630\u064a\u0631\u0627\u062a: \u0645\u0639\u0637\u0651\u0644")',
        '            _wm = await _trans(\'warnings_management\', lang, "\u26a0\ufe0f")',
        '            _sep = "\u2501" * 17',
        '            _title = _wm + chr(10) + _sep + chr(10) + "\U0001f4cc \u0627\u0644\u062d\u0627\u0644\u0629: " + _status',
        '            _kb = InlineKeyboardMarkup([',
        '                [InlineKeyboardButton(_toggle_text,',
        '                    callback_data=f"sec_warn_toggle:{chat_id}")],',
        '                [InlineKeyboardButton(await _trans(\'warn_count_btn\',',
        '                    lang, "\U0001f522"), callback_data=f"sec_warn_count:{chat_id}")],',
        '                [InlineKeyboardButton(await _trans(\'warn_penalty_btn\',',
        '                    lang, "\u2696\ufe0f",',
        '                    callback_data=f"sec_warn_penalty:{chat_id}")],',
        '                [InlineKeyboardButton(await _trans(',
        '                    \'warn_penalty_duration_btn\', lang, "\u23f1\ufe0f",',
        '                    callback_data=f"sec_warn_penalty_duration:{chat_id}")],',
        '                [InlineKeyboardButton(',
        '                    KeyboardFactory.get_text("back", lang),',
        '                    callback_data=f"{CB.GRP_SET}:{chat_id}")]])',
        '            await _safe_edit(query, _title,',
        '                reply_markup=_kb, bot=context.bot)',
    ]
    fixed_block = _NL.join(fixed_lines)

    content = content[:start] + fixed_block + content[next_line:]
    _write(path, content)
    print('  OK: replaced v5.7.53 block with v3 (string concatenation)')
    return 1


def main():
    print('=' * 60)
    print('  fix_warn_toggle_v3.py -- v5.7.54')
    print('=' * 60)
    print()
    fix_syntax_error()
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
