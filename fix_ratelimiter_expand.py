#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_ratelimiter_expand.py -- v5.7.44

Fixes RateLimiter internal timeout warnings:
  Warning: RateLimiter internal timeout

Cause: max_concurrent=30 hits limit when multiple channels publish
simultaneously. Each channel sends 2-3 messages (send + edit + log)
-> 10 channels x 3 = 30 concurrent sends = exactly at limit.

Fix:
  1. RATE_LIMITER max_concurrent: 30 -> 50
  2. safe_send acquire timeout: 2.0s -> 3.0s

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


def fix_ratelimiter():
    path = 'utils.py'
    content = _read(path)
    changes = 0

    old_rl = 'RATE_LIMITER = RateLimiter(max_concurrent=30, max_per_second=30)'
    new_rl = 'RATE_LIMITER = RateLimiter(max_concurrent=50, max_per_second=30)'
    if old_rl in content:
        content = content.replace(old_rl, new_rl, 1)
        changes += 1
        print('  OK: RATE_LIMITER: 30 -> 50 concurrent')

    old_timeout = 'await asyncio.wait_for(RATE_LIMITER.acquire(), timeout=2.0)'
    new_timeout = 'await asyncio.wait_for(RATE_LIMITER.acquire(), timeout=3.0)'
    if old_timeout in content:
        content = content.replace(old_timeout, new_timeout, 1)
        changes += 1
        print('  OK: safe_send acquire timeout: 2.0s -> 3.0s')

    if changes > 0:
        _write(path, content)
    return changes


def main():
    print('=' * 60)
    print('  fix_ratelimiter_expand.py -- v5.7.44')
    print('=' * 60)
    print()
    changes = fix_ratelimiter()
    print()
    print('--- Syntax verification ---')
    import ast
    try:
        with open(os.path.join(_BASE_DIR, 'utils.py')) as f:
            ast.parse(f.read())
        print('OK: utils.py syntax OK')
    except SyntaxError as e:
        print(f'ERROR: SYNTAX ERROR line {e.lineno}: {e.msg}')
    if changes > 0:
        print('\nOK: RateLimiter expanded successfully.')
    else:
        print('\nSKIP: No changes needed.')
    print('=' * 60)


if __name__ == '__main__':
    main()
