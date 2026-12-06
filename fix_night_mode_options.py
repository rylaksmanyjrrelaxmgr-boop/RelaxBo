#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_night_mode_options.py -- v5.7.73

Fixes night mode penalty options — ban/kick not logical for night.

BEFORE: night mode showed same 5 options as regular penalties:
  🔇 كتم | 🚫 حظر | 👢 طرد | 🔒 تقييد | ✅ لا عقوبة

AFTER: night mode shows 3 logical options only:
  🔒 إغلاق المجموعة (restrict) — admins only
  🤐 كتم الكل (mute) — mute non-admins
  ✅ مفتوح (none) — no restriction

Also updates penalty hub label for night mode.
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


def fix_night_options():
    path = 'handlers/callback_security.py'
    content = _read(path)

    if 'night_mode_options_fixed' in content:
        print('  SKIP: already fixed')
        return 0

    # Find penalty_types block and add night-specific branch
    old2 = (
        '        penalty_types = [' + _NL +
        '            (await _trans(\'mute_btn\', lang, "'
    )
    if old2 in content:
        idx = content.find('        penalty_types = [')
        if idx > 0:
            close_idx = content.find(']', idx) + 1
            old_block = content[idx:close_idx]
            new_block = (
                '        # v5.7.73 night_mode_options_fixed\n'
                '        if setting_key == \'night_action\':\n'
                '            penalty_types = [\n'
                '                ("\U0001f512 \u0625\u063a\u0644\u0627\u0642 \u0627\u0644\u0645\u062c\u0645\u0648\u0639\u0629", "restrict"),\n'
                '                ("\U0001f910 \u0643\u062a\u0645 \u0627\u0644\u0643\u0644", "mute"),\n'
                '                ("\u2705 \u0645\u0641\u062a\u0648\u062d", "none")]\n'
                '        else:\n'
                '            penalty_types = [\n'
                '                (await _trans(\'mute_btn\', lang, "\U0001f507"), "mute"),\n'
                '                (await _trans(\'ban_btn\', lang, "\U0001f6ab"), "ban"),\n'
                '                (await _trans(\'kick_btn\', lang, "\U0001f462"), "kick"),\n'
                '                (await _trans(\'restrict_btn\', lang, "\U0001f512"), "restrict"),\n'
                '                (await _trans(\'no_penalty_btn\', lang, "\U0001f6ab"), "none")]'
            )
            content = content[:idx] + new_block + content[close_idx:]
            print('  OK: night mode shows 3 logical options')
    else:
        print('  WARN: pattern not found')
        return 0

    # Update penalty hub night label
    for old_h in [
        'f"\U0001f319 \u0627\u0644\u0648\u0636\u0639 \u0627\u0644\u0644\u064a\u0644\u064a: {_PL.get(np_, np_)}"',
        'f"\U0001f319 \u0627\u0644\u0648\u0636\u0639 \u0627\u0644\u0644\u064a\u0644\u064a: {_PL.get(np_, np_)}"',
    ]:
        if old_h in content:
            new_hub = (
                'f"\U0001f319 \u0627\u0644\u0648\u0636\u0639 \u0627\u0644\u0644\u064a\u0644\u064a: "'
                ' + ("\U0001f512 \u0625\u063a\u0644\u0627\u0642" if np_ == "restrict" else'
                ' ("\U0001f910 \u0643\u062a\u0645 \u0627\u0644\u0643\u0644" if np_ == "mute" else'
                ' ("\u2705 \u0645\u0641\u062a\u0648\u062d" if np_ == "none" else _PL.get(np_, np_))))'
            )
            content = content.replace(old_h, new_hub, 1)
            print('  OK: penalty hub night label updated')
            break

    _write(path, content)
    return 1


def main():
    print('=' * 60)
    print('  fix_night_mode_options.py -- v5.7.73')
    print('=' * 60)
    print()
    fix_night_options()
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
