#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_slow_queries.py -- v5.7.43

Fixes slowest queries without breaking anything:
  1. group_security row_to_json (7.4s) -> increase cache TTL 5s -> 15s
  2. post_counts CTE (4.9s) -> add 60s cache for get_channels_to_publish
  3. auto_reply_settings -> add missing index on chat_id

Safe fixes -- don't change queries, just reduce their frequency.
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


def fix_security_cache_ttl():
    path = 'handlers/handlers_message.py'
    content = _read(path)
    old = '_SEC_SETTINGS_LOCAL_TTL = 5.0'
    new = '_SEC_SETTINGS_LOCAL_TTL = 15.0'
    if old in content:
        content = content.replace(old, new, 1)
        _write(path, content)
        print('  OK: _SEC_SETTINGS_LOCAL_TTL: 5.0s -> 15.0s (3x less DB hits)')
        return 1
    print('  SKIP: TTL already changed')
    return 0


def fix_channels_to_publish_cache():
    path = 'utils.py'
    content = _read(path)
    if '_channels_publish_cache' in content:
        print('  SKIP: channels cache already present')
        return 0
    old = 'channels = await asyncio.wait_for(' + _NL + '                        DB.get_channels_to_publish(max_channels), timeout=10)'
    new = (
        'channels = None' + _NL +
        '                    _cpc = _channels_publish_cache.get("result")' + _NL +
        '                    if _cpc and (time.monotonic() - _cpc[1]) < 60.0:' + _NL +
        '                        channels = _cpc[0]' + _NL +
        '                    if not channels:' + _NL +
        '                        channels = await asyncio.wait_for(' + _NL +
        '                            DB.get_channels_to_publish(max_channels), timeout=10)' + _NL +
        '                        _channels_publish_cache["result"] = (channels, time.monotonic())'
    )
    if old in content:
        content = content.replace(old, new, 1)
        marker = '_auto_reply_cache = {}'
        if marker in content:
            cache_line = '_channels_publish_cache: Dict[str, Any] = {}'
            content = content.replace(marker, marker + _NL + cache_line, 1)
        _write(path, content)
        print('  OK: added 60s cache for get_channels_to_publish')
        return 1
    print('  WARN: pattern not found')
    return 0


def fix_auto_reply_settings_index():
    path = 'database_tables.py'
    content = _read(path)
    if 'idx_auto_reply_settings_chat' in content:
        print('  SKIP: index already exists')
        return 0
    old = '    ("group_security", "idx_group_security_chat",'
    new = (
        '    ("auto_reply_settings", "idx_auto_reply_settings_chat",' + _NL +
        '     "auto_reply_settings(chat_id)"),' + _NL +
        '    ("group_security", "idx_group_security_chat",'
    )
    if old in content:
        content = content.replace(old, new, 1)
        old_name = '"idx_group_security_chat",'
        new_name = '"idx_auto_reply_settings_chat",' + _NL + '    "idx_group_security_chat",'
        if old_name in content:
            content = content.replace(old_name, new_name, 1)
        _write(path, content)
        print('  OK: added index auto_reply_settings(chat_id)')
        return 1
    print('  WARN: could not add index')
    return 0


def main():
    print('=' * 60)
    print('  fix_slow_queries.py -- v5.7.43')
    print('=' * 60)
    any_change = False
    print(_NL + 'handlers/handlers_message.py:')
    if fix_security_cache_ttl() > 0:
        any_change = True
    print(_NL + 'utils.py:')
    if fix_channels_to_publish_cache() > 0:
        any_change = True
    print(_NL + 'database_tables.py:')
    if fix_auto_reply_settings_index() > 0:
        any_change = True
    print(_NL + '--- Syntax verification ---')
    import ast
    all_ok = True
    for filepath in ['handlers/handlers_message.py', 'utils.py', 'database_tables.py']:
        try:
            with open(os.path.join(_BASE_DIR, filepath)) as f:
                ast.parse(f.read())
            print(f'OK: {filepath}: syntax OK')
        except SyntaxError as e:
            print(f'ERROR: {filepath}: SYNTAX ERROR line {e.lineno}: {e.msg}')
            all_ok = False
    if all_ok and any_change:
        print(f'{_NL}OK: Slow query fixes applied.')
    elif not any_change:
        print(f'{_NL}SKIP: No changes needed.')
    else:
        print(f'{_NL}WARNING: syntax errors.')
    print('=' * 60)


if __name__ == '__main__':
    main()
