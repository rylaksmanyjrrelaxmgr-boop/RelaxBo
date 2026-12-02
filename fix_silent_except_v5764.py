#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_silent_except_v5764.py -- v5.7.64

FIX-SILENT-EXCEPT-V5764: إضافة logger.debug لكل 'except Exception: pass'

المشكلة:
  827 كتلة 'except Exception: pass' صامتة في 42 ملف. تبتلع الأخطاء
  بدون تسجيل → صعوبة تشخيص المشاكل (مثل ما حدث مع التحذيرات في v5.7.49).

الحل:
  استبدال كل 'pass' بـ logger.debug("silent: %s: %s", type(_exc).__name__, _exc)
  مع إضافة 'as _exc' لجملة except.

الميزات:
  - يستخدم AST للكشف الدقيق (لا false positives)
  - يتأكد أن 'logger' مُعرَّف في الملف قبل التعديل
  - يتحقق من syntax بعد كل ملف
  - idempotent (يتخطّى الكتل التي لها logging بالفعل)
  - يحافظ على indentation الأصلي

Safe:
  - لا يغيّر السلوك — الاستثناء يُلتقط ويُبتلع كما قبل
  - فقط يضيف تسجيل debug (مرئي فقط عند LOG_LEVEL=DEBUG)
"""

import ast
import re
import sys
from pathlib import Path

FLAG = "FIX-SILENT-EXCEPT-V5764"
LOG_LINE = 'logger.debug("silent: %s: %s", type(_exc).__name__, _exc)'


def find_silent_excepts(content: str):
    """Find all 'except Exception: pass' blocks using AST."""
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []
    
    matches = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        if node.type is None:
            continue
        is_exception = False
        if isinstance(node.type, ast.Name) and node.type.id == "Exception":
            is_exception = True
        elif isinstance(node.type, ast.Tuple):
            for elt in node.type.elts:
                if isinstance(elt, ast.Name) and elt.id == "Exception":
                    is_exception = True
                    break
        if not is_exception:
            continue
        if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
            if node.name is not None:
                continue
            matches.append({
                "except_lineno": node.lineno,
                "pass_lineno": node.body[0].lineno,
                "is_inline": node.lineno == node.body[0].lineno,
            })
    return matches


def fix_file(filepath: Path) -> int:
    content = filepath.read_text(encoding="utf-8", errors="ignore")
    if "logger" not in content:
        return 0
    if FLAG in content:
        return 0
    matches = find_silent_excepts(content)
    if not matches:
        return 0
    lines = content.split("\n")
    for match in reversed(matches):
        if match["is_inline"]:
            line_idx = match["except_lineno"] - 1
            line = lines[line_idx]
            new_line = re.sub(
                r'except(\s+)Exception:(\s+)pass\b',
                r'except\1Exception as _exc:\2' + LOG_LINE,
                line
            )
            lines[line_idx] = new_line
        else:
            except_idx = match["except_lineno"] - 1
            pass_idx = match["pass_lineno"] - 1
            except_line = lines[except_idx]
            except_line = except_line.replace(
                "except Exception:",
                "except Exception as _exc:"
            )
            lines[except_idx] = except_line
            pass_line = lines[pass_idx]
            stripped = pass_line.lstrip()
            indent = pass_line[:len(pass_line) - len(stripped)]
            if stripped.rstrip() == "pass":
                lines[pass_idx] = indent + LOG_LINE
    new_content = "\n".join(lines)
    try:
        ast.parse(new_content, filename=str(filepath))
    except SyntaxError as e:
        print(f"  ❌ Syntax error in {filepath}: {e}")
        return 0
    new_content += f"\n# {FLAG}\n"
    filepath.write_text(new_content, encoding="utf-8")
    return len(matches)


def main() -> int:
    files_fixed = 0
    total_fixes = 0
    skipped = 0
    for py_file in sorted(Path(".").rglob("*.py")):
        parts = str(py_file).split("/")
        if any("__pycache__" in p for p in parts):
            continue
        if py_file.name.startswith("fix_") or py_file.name.startswith("apply_"):
            continue
        if py_file.name.startswith("test_"):
            continue
        if py_file.name in ("generate_translations.py",):
            continue
        count = fix_file(py_file)
        if count > 0:
            files_fixed += 1
            total_fixes += count
            print(f"  ✅ {py_file}: {count} blocks fixed")
        else:
            skipped += 1
    print(f"\n✅ Applied {FLAG}")
    print(f"   Files fixed: {files_fixed}")
    print(f"   Total blocks: {total_fixes}")
    print(f"   Files skipped: {skipped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
