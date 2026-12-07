#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_penalty_migrate_v5776.py -- v5.7.76

FIX-PENALTY-MIGRATE: migration وقت التشغيل يحدّث المجموعات الموجودة.
"""

import ast
import sys
from pathlib import Path

FILE = Path("database.py")
FLAG = "FIX-PENALTY-MIGRATE-V5776"

OLD = '''    async def initialize_db(self) -> bool:
        result = await self._bootstrap(with_background=True)
        if result:
            logger.info("✅ تم تهيئة DB")
        return result'''

NEW = '''    async def initialize_db(self) -> bool:
        result = await self._bootstrap(with_background=True)
        if result:
            # 🆕 v5.7.76 FIX-PENALTY-MIGRATE: update existing chats
            try:
                async with self.acquire() as conn:
                    already = await conn.fetchval(
                        "SELECT value FROM bootstrap_meta WHERE key = $1",
                        'penalty_migrated_v5776')
                    if not already:
                        r1 = await conn.execute(
                            "UPDATE group_security SET auto_penalty = 'mute' "
                            "WHERE auto_penalty = 'none' OR auto_penalty IS NULL")
                        r2 = await conn.execute(
                            "UPDATE group_security SET warn_penalty = 'mute' "
                            "WHERE warn_penalty = 'ban'")
                        r3 = await conn.execute(
                            "UPDATE group_security SET delete_penalty = 'mute' "
                            "WHERE delete_penalty = 'none' OR delete_penalty IS NULL")
                        await conn.execute(
                            "INSERT INTO bootstrap_meta (key, value) "
                            "VALUES ('penalty_migrated_v5776', '1') "
                            "ON CONFLICT (key) DO UPDATE SET value = '1'")
                        logger.info(
                            "🆕 v5.7.76 penalty migration: "
                            "auto=%s warn=%s delete=%s", r1, r2, r3)
                    else:
                        logger.debug("v5.7.76 penalty migration: already done")
            except Exception as _pm_e:
                logger.warning("v5.7.76 penalty migration: %s", _pm_e)
            logger.info("✅ تم تهيئة DB")
        return result'''


def main() -> int:
    if not FILE.exists():
        print(f"❌ {FILE} غير موجود")
        return 1
    content = FILE.read_text(encoding="utf-8")
    if FLAG in content:
        print(f"✅ SKIP: {FLAG} already applied")
        return 0
    if OLD not in content:
        print(f"⚠️ Pattern not found")
        if "penalty_migrated_v5776" in content:
            print("  Already has migration code")
            return 0
        print(f"  ❌ Could not find insertion point")
        return 1
    content = content.replace(OLD, NEW, 1)
    try:
        ast.parse(content, filename=str(FILE))
    except SyntaxError as e:
        print(f"❌ Syntax error: {e}")
        return 1
    content += f"\n# {FLAG}\n"
    FILE.write_text(content, encoding="utf-8")
    print(f"✅ Applied {FLAG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
