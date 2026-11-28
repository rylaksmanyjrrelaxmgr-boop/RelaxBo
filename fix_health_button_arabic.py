#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_health_button_arabic.py -- v5.7.41

Changes admin_health button text to Arabic in buttons_config_ar.json
"""
import os
import json

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _read(path):
    with open(os.path.join(_BASE_DIR, path), 'r', encoding='utf-8') as f:
        return f.read()


def _write(path, content):
    with open(os.path.join(_BASE_DIR, path), 'w', encoding='utf-8') as f:
        f.write(content)


def fix_arabic_text():
    path = 'buttons_config_ar.json'
    content = _read(path)
    data = json.loads(content)
    texts = data.get('texts', {})
    if texts.get('admin_health') == '\U0001f4ca \u062a\u0642\u0631\u064a\u0631 \u0627\u0644\u062d\u0627\u0644\u0629':
        print('  SKIP: already Arabic')
        return 0
    texts['admin_health'] = '\U0001f4ca \u062a\u0642\u0631\u064a\u0631 \u0627\u0644\u062d\u0627\u0644\u0629'
    data['texts'] = texts
    _write(path, json.dumps(data, ensure_ascii=False, indent=2))
    print('  OK: admin_health = Arabic text')
    return 1


def main():
    print('=' * 60)
    print('  fix_health_button_arabic.py -- v5.7.41')
    print('=' * 60)
    print()
    fix_arabic_text()
    print('=' * 60)


if __name__ == '__main__':
    main()
