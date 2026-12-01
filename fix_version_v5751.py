#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_version_v5751.py -- v5.7.51

Updates version markers:
  1. bot.py: v5.7.29 -> v5.7.51 + add perf_sd3-sd6 markers
  2. README.md: v5.7.44 -> v5.7.51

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


def fix_bot_version():
    path = 'bot.py'
    content = _read(path)
    old_ver = '"\U0001f4e6 bot.py: v5.7.29 |'
    new_ver = '"\U0001f4e6 bot.py: v5.7.51 |'
    if old_ver in content:
        content = content.replace(old_ver, new_ver, 1)
        print('  OK: bot.py version: v5.7.29 -> v5.7.51')
    elif 'v5.7.51' in content:
        print('  SKIP: bot.py already v5.7.51')
        return 0
    else:
        print('  WARN: version string not found')
        return 0
    old_sd = 'perf_sd2=on(mv_refresh+batch_flush+par_analysis)",'
    new_sd = (
        'perf_sd2=on(mv_refresh+batch_flush+par_analysis) | "\n'
        '        "perf_sd3=on(slowmode_bg+penalty_parallel) | "\n'
        '        "perf_sd4=on(ratelimiter_release_fix+warn_parallel+penalty_msg_bg) | "\n'
        '        "perf_sd5=on(db_pool_min20+ratelimiter_50concurrent+send_timeout_3s+slow_query_cache) | "\n'
        '        "perf_sd6=on(cpu_clamp+audit_procpool+semaphore_leak_fix+violation_count_fix)",'
    )
    if old_sd in content:
        content = content.replace(old_sd, new_sd, 1)
        print('  OK: added perf_sd3-sd6 markers')
    _write(path, content)
    return 1


def fix_readme():
    path = 'README.md'
    try:
        content = _read(path)
    except FileNotFoundError:
        print('  SKIP: README.md not found')
        return 0
    old_ver = '\u0627\u0644\u0625\u0635\u062f\u0627\u0631: v5.7.44'
    new_ver = '\u0627\u0644\u0625\u0635\u062f\u0627\u0631: v5.7.51'
    if old_ver in content:
        content = content.replace(old_ver, new_ver, 1)
        _write(path, content)
        print('  OK: README.md version: v5.7.44 -> v5.7.51')
        return 1
    elif 'v5.7.51' in content:
        print('  SKIP: README.md already v5.7.51')
        return 0
    print('  WARN: README version not found')
    return 0


def main():
    print('=' * 60)
    print('  fix_version_v5751.py -- v5.7.51')
    print('=' * 60)
    any_change = False
    print()
    if fix_bot_version() > 0:
        any_change = True
    print()
    if fix_readme() > 0:
        any_change = True
    print()
    print('--- Syntax verification ---')
    import ast
    try:
        with open(os.path.join(_BASE_DIR, 'bot.py')) as f:
            ast.parse(f.read())
        print('OK: bot.py syntax OK')
    except SyntaxError as e:
        print(f'ERROR: SYNTAX ERROR line {e.lineno}: {e.msg}')
    if any_change:
        print('\nOK: Version updated to v5.7.51.')
    else:
        print('\nSKIP: No changes needed.')
    print('=' * 60)


if __name__ == '__main__':
    main()
