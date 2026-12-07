#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_violation_strikes_buttons.py -- v5.7.79

Converts violation strikes from text input to buttons.

BEFORE: bot asks "🔢 أرسل عدد المخالفات" and user types a number
AFTER:  bot shows buttons [1] [2] [3] [4] [5] [10] with ✅ on current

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


def fix_violation_strikes():
    path = 'handlers/callback_security.py'
    content = _read(path)

    if 'violation_strikes_buttons_fixed' in content:
        print('  SKIP: already fixed')
        return 0

    # Add set_violation_strikes handler (processes button clicks)
    new_handler = _NL.join([
        '        # v5.7.79: button-based violation strikes selection',
        '        if data.startswith("set_violation_strikes:"):',
        '            parts = data.split(":")',
        '            chat_id = _coerce_int(parts[1]) if len(parts) > 1 else None',
        '            count = _coerce_int(parts[2]) if len(parts) > 2 else 3',
        '            if chat_id is None:',
        '                return await _invalid_data(query, context, lang)',
        '            if not await _require_sec_auth(query, context, user_id,',
        '                                            chat_id, lang):',
        '                return True',
        '            await DB.update_security_settings(chat_id, violation_strikes=count)',
        '            await SecurityCallbacks._invalidate_security_settings_cache(chat_id)',
        '            try:',
        '                await _safe_answer(query, "\u2705 \u062a\u0645 \u062a\u062d\u062f\u064a\u062b \u0639\u062f\u062f \u0627\u0644\u0645\u062e\u0627\u0644\u0641\u0627\u062a: " + str(count))',
        '            except Exception:',
        '                pass',
        '            await SecurityCallbacks._show_penalty_hub(query, context, chat_id, lang)',
        '            return True',
        '',
    ])

    # Find old text-based handler
    old_handler = 'if data.startswith("sec_set_violation_strikes:"):'
    idx = content.find(old_handler)
    if idx < 0:
        print('  WARN: sec_set_violation_strikes not found')
        return 0

    next_handler = content.find('        # \u2500\u2500\u2500 sec_set_violation_duration', idx)
    if next_handler < 0:
        next_handler = content.find('        if data.startswith("sec_set_violation_duration', idx)
    if next_handler < 0:
        print('  WARN: cannot find end')
        return 0

    new_block = _NL.join([
        'if data.startswith("sec_set_violation_strikes:"):',
        '            chat_id = _extract_chat_id(data)',
        '            if chat_id is None:',
        '                return await _invalid_data(query, context, lang)',
        '            if not await _require_sec_auth(query, context, user_id,',
        '                                            chat_id, lang):',
        '                return True',
        '            # v5.7.79: show buttons not text',
        '            settings = await SecurityCallbacks._get_security_settings_cached(chat_id)',
        '            current = _coerce_int(settings.get(\'violation_strikes\'), 3)',
        '            counts = [1, 2, 3, 4, 5, 10]',
        '            kb = []; row = []',
        '            for n in counts:',
        '                icon = "\u2705 " if n == current else ""',
        '                row.append(InlineKeyboardButton(f"{icon}{n}",',
        '                    callback_data=f"set_violation_strikes:{chat_id}:{n}"))',
        '                if len(row) == 3:',
        '                    kb.append(row); row = []',
        '            if row:',
        '                kb.append(row)',
        '            kb.append([InlineKeyboardButton(',
        '                KeyboardFactory.get_text("back", lang),',
        '                callback_data=f"sec_violation_settings:{chat_id}")])',
        '            _title = "\U0001f522 \u0639\u062f\u062f \u0627\u0644\u0645\u062e\u0627\u0644\u0641\u0627\u062a"',
        '            _cur = "\u0627\u0644\u062d\u0627\u0644\u064a: " + str(current)',
        '            await _safe_edit(query, _title + chr(10) + _cur,',
        '                reply_markup=InlineKeyboardMarkup(kb), bot=context.bot)',
        '            return True',
        '',
        '        ',
    ])

    content = content[:idx] + new_handler + new_block + content[next_handler:]
    content = '# violation_strikes_buttons_fixed\n' + content

    _write(path, content)
    print('  OK: violation strikes now uses buttons')
    return 1


def main():
    print('=' * 60)
    print('  fix_violation_strikes_buttons.py -- v5.7.79')
    print('=' * 60)
    print()
    fix_violation_strikes()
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
