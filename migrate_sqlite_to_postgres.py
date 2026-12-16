#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
migrate_sqlite_to_postgres.py (v1.0.0)
======================================
ترحيل نسخة SQLite الاحتياطية إلى PostgreSQL — مبني خصيصاً لمشروع RelaxBo،
لكنه يعمل مع أي ملف SQLite 3 عام.

الاستخدام الأساسي:

    1) الوضع الكامل (full): إنشاء الجداول + نقل البيانات + الفهارس + sequences
       python migrate_sqlite_to_postgres.py \
           --sqlite uploaded_20261211_194059_backup_20261203_215602.db \
           --dsn "postgresql://USER:PASS@HOST:5432/DBNAME" --drop

    2) وضع النقل فقط (data-only): الجداول موجودة مسبقاً
       (أنشأها البوت نفسه عبر create_tables_postgres عند تشغيله مرة واحدة)
       python migrate_sqlite_to_postgres.py --mode data-only \
           --sqlite backup.db --dsn "$DATABASE_URL"

المتطلبات:
    pip install psycopg2-binary

يقوم السكربت بـ:
    - التحقق من أن الملف فعلاً SQLite 3 (بmagic bytes وليس بالثقة)
    - تحويل الأنواع (INT -> BIGINT, REAL -> DOUBLE PRECISION, BLOB -> BYTEA ...)
    - نقل البيانات على دفعات سريعة (execute_values)
    - إنشاء الفهارس من sqlite_master (مع تنظيف صياغة SQLite)
    - إضافة قيود FOREIGN KEY (بعد النقل، مع تحمل الأخطاء)
    - إصلاح sequences لكل عمود auto-increment (setval = MAX(id))
    - تقرير تحقق نهائي يقارن عدد الصفوف في كل جدول (migration_report.txt)

ترتيب التنفيذ (full): DROP(اختياري) -> CREATE TABLE -> COPY -> INDEX -> FK -> SEQUENCES -> VERIFY
"""

import argparse
import os
import re
import sqlite3
import sys
import time

try:
    import psycopg2
    from psycopg2.extras import execute_values
except ImportError:
    sys.exit("[خطأ] psycopg2 غير مثبت. نفّذ:  pip install psycopg2-binary")

SQLITE_MAGIC = b"SQLite format 3\x00"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ""}
BATCH_DEFAULT = 1000


# ----------------------------------------------------------------------
# أدوات مساعدة
# ----------------------------------------------------------------------
def mask_dsn(dsn: str) -> str:
    """إخفاء كلمة المرور عند طباعة سلسلة الاتصال."""
    return re.sub(r"://([^:/@]+):([^@]*)@", r"://\1:***@", dsn)


def normalize_dsn(dsn: str, sslmode: str) -> str:
    """توحيد صيغة DSN: postgres:// -> postgresql:// + sslmode تلقائي للمضيفين البعيدين."""
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://"):]
    if not dsn.startswith("postgresql://") and not dsn.startswith("postgresql "):
        # قد تكون سلسلة مفصولة بمسافات مثل "host=... dbname=..."
        return dsn
    # هل المضيف محلي؟ (يشمل مقبس unix على شكل host=/path داخل الاستعلام)
    m = re.match(r"postgresql://([^/?]*)/([^?]*)(\?.*)?", dsn)
    is_local = False
    if m:
        host_part = m.group(1)
        host = host_part.split("@")[-1].split(":")[0] if host_part else ""
        is_local = host.lower() in LOCAL_HOSTS
        if not host_part:
            is_local = True
    if "host=/" in dsn or "host=/tmp" in dsn:
        is_local = True
    has_ssl = "sslmode=" in dsn
    if sslmode and sslmode != "auto":
        dsn = re.sub(r"[?&]sslmode=[^&]*", "", dsn)
        sep = "&" if "?" in dsn else "?"
        return dsn + sep + "sslmode=" + sslmode
    if not has_ssl and not is_local:
        sep = "&" if "?" in dsn else "?"
        dsn = dsn + sep + "sslmode=require"
    return dsn


def build_truncate_sql(table_names):
    """Build a non-cascading TRUNCATE for exactly the selected tables."""
    names = list(dict.fromkeys(table_names))
    if not names:
        return None
    return "TRUNCATE TABLE " + ", ".join(q(name) for name in names) + ";"


def build_drop_sql(table_names):
    """Drop only the named tables; external FK dependencies must fail safely."""
    names = list(dict.fromkeys(table_names))
    if not names:
        return None
    return "DROP TABLE IF EXISTS " + ", ".join(q(name) for name in names) + ";"


def q(name: str) -> str:
    """توليد معرّف PostgreSQL آمن: صغير بدون أقواس إن أمكن."""
    if re.fullmatch(r"[a-z_][a-z0-9_]*", name or ""):
        return name
    return '"' + (name or "").replace('"', '""') + '"'


def sql_literal(v):
    """تمثيل نصي آمن لقيمة DEFAULT بسيطة."""
    if v is None:
        return None
    v = v.strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", v):
        return v
    if v.upper() in ("NULL", "TRUE", "FALSE"):
        return v.upper()
    if v.upper() in ("CURRENT_TIMESTAMP", "CURRENT_TIME", "CURRENT_DATE"):
        return v.upper()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        return "'" + v[1:-1].replace("'", "''") + "'"
    return None  # لا نستطيع ترجمتها بأمان


def split_top_level(text: str):
    """تقسيم نص على الفواصل العلوية فقط مع احترام الأقواس وعلامات الاقتباس."""
    items, buf, depth, in_str, quote_ch = [], [], 0, False, ""
    i = 0
    while i < len(text):
        ch = text[i]
        if in_str:
            buf.append(ch)
            if ch == quote_ch:
                if i + 1 < len(text) and text[i + 1] == quote_ch:
                    buf.append(text[i + 1])
                    i += 1
                else:
                    in_str = False
        elif ch in ("'", '"'):
            in_str, quote_ch = True, ch
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            items.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
        i += 1
    last = "".join(buf).strip()
    if last:
        items.append(last)
    return items


def map_type(decl: str, is_integer_pk: bool = False) -> str:
    """تحويل نوع SQLite المصرّح به إلى نوع PostgreSQL مناسب."""
    t = (decl or "").upper()
    if "INT" in t:
        return "BIGSERIAL" if is_integer_pk else "BIGINT"
    if "CHAR" in t or "CLOB" in t or "TEXT" in t:
        return "TEXT"
    if "BLOB" in t:
        return "BYTEA"
    if "REAL" in t or "FLOA" in t or "DOUB" in t:
        return "DOUBLE PRECISION"
    if "NUMER" in t or "DECI" in t:
        return "NUMERIC"
    if "BOOL" in t:
        return "BOOLEAN"
    if "DATE" in t or "TIME" in t:
        # تُنقل كما هي نصاً لضمان حفظ القيم دون فقدان، والبوت يقرأها بنفسه
        return "TEXT"
    return "TEXT"  # نوع غير معلن أو غريب -> TEXT


class TableInfo:
    """معلومات جدول SQLite كما استُخرجت من الملف المصدر."""

    def __init__(self, name, create_sql, columns, without_rowid):
        self.name = name
        self.create_sql = create_sql or ""
        self.without_rowid = without_rowid
        self.columns = columns          # [Column]
        self.inline_fks = []            # (col, parent, pcols, actions)
        self.table_fks = []             # (cols, parent, pcols, actions)
        self.composite_pk = None        # [cols]
        self.pg_cols = None             # أعمدة موجودة فعلاً في PG (data-only)

    @property
    def col_names(self):
        return [c.name for c in self.columns]

    def has_autoincrement(self):
        return any(c.autoincrement for c in self.columns)


class Column:
    def __init__(self, name, decl_type, pk, notnull, dflt_value):
        self.name = name
        self.decl_type = decl_type
        self.pk = pk
        self.notnull = notnull
        self.dflt_value = dflt_value
        self.autoincrement = False
        self.unique_inline = False
        self.inline_ref = None          # (parent, pcols, actions)
        self.pg_type = None


def parse_create_table(sql: str):
    """تفكيك CREATE TABLE إلى أعمدة وقيود، مع استخراج REFERENCES."""
    sql = sql.strip().rstrip(";")
    m = re.match(
        r'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"?((?:[\w"]+(?:\.)?)*)"?\s*\((.*)\)(.*)$',
        sql, re.S | re.I,
    )
    if not m:
        return None, None, False
    body, tail = m.group(2), m.group(3) or ""
    without_rowid = bool(re.search(r"WITHOUT\s+ROWID", tail, re.I))

    cols, table_fks, composite_pk, named_constraints = [], [], [], []
    for part in split_top_level(body):
        part = part.strip()
        if not part:
            continue
        upper = part.upper()
        if upper.startswith(("PRIMARY KEY", "UNIQUE", "CHECK", "CONSTRAINT", "FOREIGN KEY")):
            pk_m = re.match(r"PRIMARY\s+KEY\s*\(([^)]+)\)", part, re.I)
            if pk_m:
                composite_pk = [c.strip() for c in pk_m.group(1).split(",")]
            fk_m = re.match(
                r"FOREIGN\s+KEY\s*\(([^)]+)\)\s*REFERENCES\s+\"?([\w]+)\"?\s*(\([^)]+\))?(.*)$",
                part, re.I | re.S,
            )
            if fk_m:
                fcols = [c.strip().strip('"') for c in fk_m.group(1).split(",")]
                pcols = [c.strip() for c in (fk_m.group(3) or "()")[1:-1].split(",")] if fk_m.group(3) else []
                table_fks.append((fcols, fk_m.group(2), pcols, (fk_m.group(4) or "").strip()))
            else:
                named_constraints.append(part)
            continue
        # تعريف عمود
        tokens = re.match(r'"?([\w]+)"?\s+([^\s,]+)?', part)
        if not tokens:
            continue
        col = Column(tokens.group(1), tokens.group(2) or "", 0, 0, None)
        rest_upper = part.upper()
        col.autoincrement = "AUTOINCREMENT" in rest_upper
        col.unique_inline = bool(re.search(r"\bUNIQUE\b", rest_upper))
        ref_m = re.search(
            r'REFERENCES\s+"?([\w]+)"?\s*(\([^)]+\))?((?:\s+ON\s+(?:DELETE|UPDATE)\s+[^,]*)*)',
            part, re.I,
        )
        if ref_m:
            pcols = [c.strip() for c in (ref_m.group(2) or "()")[1:-1].split(",")] if ref_m.group(2) else []
            col.inline_ref = (ref_m.group(1), pcols, (ref_m.group(3) or "").strip())
        cols.append(col)
    return cols, {"table_fks": table_fks, "composite_pk": composite_pk,
                  "named_constraints": named_constraints}, without_rowid


# ----------------------------------------------------------------------
# المهاجر
# ----------------------------------------------------------------------
class Migrator:
    def __init__(self, args):
        self.args = args
        self.report_lines = []
        self.warnings = []
        self.stats = {"tables": 0, "rows": 0, "indexes": 0, "fks_ok": 0, "fks_fail": 0}
        self.src = None
        self.dst = None
        self.tables = []

    # ---------------- المرحلة 0: فحص الملف المصدر ----------------
    def check_source(self):
        path = self.args.sqlite
        if not os.path.isfile(path):
            sys.exit(f"[خطأ] الملف غير موجود: {path}")
        with open(path, "rb") as f:
            header = f.read(16)
        if header != SQLITE_MAGIC:
            sys.exit(
                "[خطأ] الملف ليس SQLite 3 صالحاً (الترويسة غير مطابقة).\n"
                "      إن كان من نوع النسخ المشفّرة في البوت ففكّ التشفير أولاً."
            )
        size_mb = os.path.getsize(path) / (1024 * 1024)
        self.log(f"[مصدر] {path} ({size_mb:.1f} م.ب) — ترويسة SQLite 3 صحيحة")

    def connect_source(self):
        self.src = sqlite3.connect(f"file:{self.args.sqlite}?mode=ro", uri=True)
        self.src.row_factory = sqlite3.Row

    def connect_target(self):
        dsn_raw = self.args.dsn or os.environ.get("DATABASE_URL") or ""
        if not dsn_raw and not self.args.dry_run:
            sys.exit("[خطأ] لا يوجد --dsn ولا متغير DATABASE_URL مضبوط.")
        dsn = normalize_dsn(dsn_raw, self.args.sslmode)
        self.log(f"[هدف] {mask_dsn(dsn)}")
        self.dst = psycopg2.connect(dsn)
        self.dst.autocommit = False

    # ---------------- المرحلة 1: استكشاف الجداول ----------------
    def introspect(self):
        rows = self.src.execute(
            "SELECT name, type, sql FROM sqlite_master "
            "WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        views = [r["name"] for r in rows if r["type"] == "view"]
        if views:
            self.warnings.append("تجاهلت views: " + ", ".join(views))
        for r in rows:
            if r["type"] != "table":
                continue
            if self.args.only and r["name"] not in self.args.only:
                continue
            if self.args.skip and r["name"] in self.args.skip:
                continue
            pragmas = self.src.execute('PRAGMA table_info("' + r["name"] + '")').fetchall()
            cols, extra, without_rowid = parse_create_table(r["sql"] or "")
            if cols is None:
                self.warnings.append(f"تعذر تفكيك DDL للجدول {r['name']} — تجاهلته")
                continue
            by_name = {c.name: c for c in cols}
            for p in pragmas:
                c = by_name.get(p["name"])
                if c:
                    c.pk = p["pk"]
                    c.notnull = p["notnull"] or c.pk > 0
                    c.dflt_value = p["dflt_value"]
            # مفتاح مركّب من pragma إن لم يظهر في DDL
            pks = [p["name"] for p in pragmas if p["pk"] > 0]
            if len(pks) > 1 and not extra["composite_pk"]:
                extra["composite_pk"] = pks
            t = TableInfo(r["name"], r["sql"], cols, without_rowid)
            t.table_fks = extra["table_fks"]
            t.composite_pk = extra["composite_pk"]
            for c in cols:
                if c.inline_ref:
                    t.inline_fks.append((c.name, c.inline_ref[0], c.inline_ref[1], c.inline_ref[2]))
            self.tables.append(t)
        self.stats["tables"] = len(self.tables)
        self.log(f"[استكشاف] جداول للنقل: {self.stats['tables']}"
                 + (f" — تجاهلت: {', '.join(views)}" if views else ""))

    # ---------------- المرحلة 2: بناء DDL (وضع full) ----------------
    def build_ddl(self):
        ddl = []
        for t in self.tables:
            pk_cols = [c for c in t.columns if c.pk > 0]
            single_pk = pk_cols[0] if len(pk_cols) == 1 else None
            defs = []
            for c in t.columns:
                is_int_pk = single_pk is c and "INT" in (c.decl_type or "").upper()
                c.pg_type = map_type(c.decl_type, is_int_pk)
                line = f"{q(c.name)} {c.pg_type}"
                if c is single_pk:
                    line += " PRIMARY KEY"
                    if is_int_pk:
                        c.autoincrement = True  # BIGSERIAL يرافقها sequence
                elif t.composite_pk and c.name in t.composite_pk:
                    line += " NOT NULL"
                elif c.notnull:
                    line += " NOT NULL"
                if c.unique_inline and c is not single_pk:
                    line += " UNIQUE"
                lit = sql_literal(c.dflt_value) if c.dflt_value is not None else None
                if lit is not None and "SERIAL" not in c.pg_type:
                    line += f" DEFAULT {lit}"
                elif c.dflt_value is not None and lit is None:
                    self.warnings.append(
                        f"{t.name}.{c.name}: تجاهلت DEFAULT غير قابل للترجمة ({c.dflt_value})")
                defs.append(line)
            if t.composite_pk:
                defs.append("PRIMARY KEY (" + ", ".join(q(x) for x in t.composite_pk) + ")")
            ddl.append("CREATE TABLE " + q(t.name) + " (\n    " + ",\n    ".join(defs) + "\n);")
        return ddl

    def create_tables(self):
        cur = self.dst.cursor()
        current_stmt = "<DROP/CREATE SCHEMA>"
        try:
            if self.args.drop:
                drop_sql = build_drop_sql(t.name for t in self.tables)
                if drop_sql:
                    # One non-cascading statement: external dependencies fail
                    # safely. Keep DROP and all CREATE statements in one
                    # transaction so a later DDL error restores the old schema.
                    current_stmt = drop_sql
                    cur.execute(drop_sql)
            for stmt in self.build_ddl():
                current_stmt = stmt
                cur.execute(stmt)
            # Commit the destructive drop only after every table was created.
            self.dst.commit()
        except psycopg2.Error as e:
            self.dst.rollback()
            sys.exit(f"[خطأ] فشل إنشاء الجداول: {e}\nالعبارة:\n{current_stmt}\n"
                     "تم التراجع عن معاملة المخطط. إن كانت الجداول موجودة مسبقاً "
                     "أضف --drop أو استخدم --mode data-only.")
        self.log(f"[مخطط] أُنشئت {len(self.tables)} جدولاً في PostgreSQL")

    # ---------------- المرحلة 3: نسخ البيانات ----------------
    def pg_columns_of(self, table):
        """أعمدة الجدول في PostgreSQL مع أنواعها: {الاسم: النوع}."""
        cur = self.dst.cursor()
        cur.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = %s",
            (table,),
        )
        return {r[0]: r[1] for r in cur.fetchall()}

    @staticmethod
    def make_converter(pg_type):
        """محوّل قيم عند اختلاف نوع العمود الهدف عن قيمة SQLite."""
        if pg_type == "boolean":
            def conv(v):
                if v is None or isinstance(v, bool):
                    return v
                if isinstance(v, (int, float)):
                    return bool(v)
                if isinstance(v, str):
                    return v.strip().lower() in ("1", "t", "true", "y", "yes", "on")
                return v
            return conv
        if pg_type == "bytea":
            def conv(v):
                return v.encode("utf-8", "replace") if isinstance(v, str) else v
            return conv
        return None

    def copy_table(self, t):
        src_cols = t.col_names
        pg_types = None
        if self.args.mode == "data-only":
            pg_types = self.pg_columns_of(t.name)
            if not pg_types:
                self.warnings.append(f"data-only: جدول {t.name} غير موجود في PostgreSQL — تجاهلته")
                return 0
            missing = [c for c in src_cols if c not in pg_types]
            if missing:
                self.warnings.append(
                    f"{t.name}: أعمدة غير موجودة في PostgreSQL تجاهلتها: {', '.join(missing)}")
            use_cols = [c for c in src_cols if c in pg_types]
        else:
            use_cols = src_cols
        if not use_cols:
            return 0

        # محوّلات القيم حسب نوع العمود الهدف (boolean/bytea ...)
        if pg_types:
            convs = [self.make_converter(pg_types.get(c)) for c in use_cols]
        else:
            convs = [None] * len(use_cols)
        any_conv = any(c is not None for c in convs)

        collist = ", ".join(q(c) for c in use_cols)
        insert = "INSERT INTO " + q(t.name) + " (" + collist + ") VALUES %s"

        select = "SELECT " + ", ".join(q(c) for c in use_cols) + " FROM " + q(t.name)
        cur_out = self.dst.cursor()
        total = 0
        t0 = time.time()
        sel_cur = self.src.execute(select)
        while True:
            rows = sel_cur.fetchmany(self.args.batch)
            if not rows:
                break
            if any_conv:
                batch = [tuple(cv(v) if cv else v for cv, v in zip(convs, r)) for r in rows]
            else:
                batch = [tuple(r) for r in rows]
            try:
                execute_values(cur_out, insert, batch, page_size=self.args.batch)
                # With --truncate, keep the truncate and every inserted batch
                # in one transaction. A failed batch then restores the
                # pre-migration target rows instead of leaving it half-empty.
                if not self.args.truncate:
                    self.dst.commit()
            except psycopg2.Error as e:
                self.dst.rollback()
                sys.exit(f"[خطأ] فشل إدراج بيانات الجول {t.name}: {e}")
            total += len(batch)
        dt = time.time() - t0
        self.log(f"[نقل] {t.name}: {total} صفّاً في {dt:.1f} ث")
        self.stats["rows"] += total
        return total

    # ---------------- المرحلة 4: الفهارس ----------------
    def create_indexes(self):
        rows = self.src.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type = 'index' AND sql IS NOT NULL"
        ).fetchall()
        cur = self.dst.cursor()
        for r in rows:
            if r["tbl_name"] not in [t.name for t in self.tables]:
                continue
            stmt = r["sql"].strip().rstrip(";")
            # تنظيف تخصيصات SQLite غير المدعومة في PostgreSQL
            stmt = re.sub(r"\s+COLLATE\s+NOCASE", "", stmt, flags=re.I)
            stmt = re.sub(r"\s+COLLATE\s+BINARY", "", stmt, flags=re.I)
            stmt = re.sub(r"ASC(?=\s*[,)])", "", stmt, flags=re.I)
            try:
                cur.execute(stmt)
                self.dst.commit()
                self.stats["indexes"] += 1
            except psycopg2.Error as e:
                self.dst.rollback()
                self.warnings.append(f"فهرس {r['name']}: تخطيته ({e}). الأصل: {stmt[:80]}")
        self.log(f"[فهارس] أُنشئ {self.stats['indexes']} فهرساً")

    # ---------------- المرحلة 5: قيود FOREIGN KEY ----------------
    def add_foreign_keys(self):
        if self.args.mode == "data-only" or not self.args.fks:
            return
        cur = self.dst.cursor()
        for t in self.tables:
            pairs = []
            for col, parent, pcols, actions in t.inline_fks:
                pairs.append((f"FOREIGN KEY ({q(col)}) REFERENCES {q(parent)} "
                              f"({', '.join(q(p) for p in pcols)})" if pcols else
                              f"FOREIGN KEY ({q(col)}) REFERENCES {q(parent)}")
                             + (f" {actions}" if actions else ""))
            for cols, parent, pcols, actions in t.table_fks:
                pairs.append(f"FOREIGN KEY ({', '.join(q(c) for c in cols)}) REFERENCES {q(parent)} "
                             f"({', '.join(q(p) for p in pcols)})"
                             + (f" {actions}" if actions else ""))
            for i, fk in enumerate(pairs, 1):
                cname = f"fk_{t.name}_{i}"
                try:
                    cur.execute(
                        "ALTER TABLE " + q(t.name) + " ADD CONSTRAINT " + q(cname) + " " + fk + ";")
                    self.dst.commit()
                    self.stats["fks_ok"] += 1
                except psycopg2.Error as e:
                    self.dst.rollback()
                    self.stats["fks_fail"] += 1
                    self.warnings.append(
                        f"قيد FK {cname} لم يُضف ({str(e).splitlines()[0]}) — "
                        "راجع بيانات يتيمة ثم أضفه يدوياً.")
        self.log(f"[قيود] FK أُضيفت: {self.stats['fks_ok']}"
                 f" / فشلت: {self.stats['fks_fail']}")

    # ---------------- المرحلة 6: إصلاح sequences ----------------
    def fix_sequences(self):
        cur = self.dst.cursor()
        cur.execute(
            "SELECT table_name, column_name, column_default FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND column_default LIKE 'nextval%'")
        fixed = 0
        for tbl, col, dflt in cur.fetchall():
            m = re.search(r"nextval\('([^':]+)", dflt or "")
            if not m:
                continue
            seq = m.group(1)
            # 🆕 FIX-SQL-INJECTION: تحقق من المُعرّفات قبل بناء SQL
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.]*", tbl or ""):
                continue
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", col or ""):
                continue
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.]*", seq or ""):
                continue
            try:
                cur.execute("SELECT COALESCE(MAX(" + q(col) + "), 0) FROM " + q(tbl))
                mx = cur.fetchone()[0]
                if mx and mx > 0:
                    # parameterized — seq و mx كقيم وليس نصاً مدمجاً
                    cur.execute("SELECT setval(%s, %s, true)", (seq, int(mx)))
                else:
                    cur.execute("SELECT setval(%s, 1, false)", (seq,))
                self.dst.commit()
                fixed += 1
            except psycopg2.Error:
                self.dst.rollback()
        self.log(f"[sequences] صُحّحت {fixed} سلسلة ترقيم تلقائي")

    # ---------------- المرحلة 7: التحقق ----------------
    def verify(self):
        cur = self.dst.cursor()
        lines = ["", "الجدول".ljust(28) + "SQLite".rjust(10) + "PostgreSQL".rjust(12) + "   الحالة"]
        all_ok = True
        pg_tables = {t.name for t in self.tables if self.pg_columns_of(t.name)}
        for t in self.tables:
            s = self.src.execute("SELECT COUNT(*) FROM " + q(t.name)).fetchone()[0]
            if t.name not in pg_tables:
                lines.append(t.name.ljust(28) + str(s).rjust(10) + "--".rjust(12)
                             + "   غير موجود في الهدف")
                continue
            cur.execute("SELECT COUNT(*) FROM " + q(t.name))
            p = cur.fetchone()[0]
            ok = (s == p)
            all_ok = all_ok and ok
            lines.append(t.name.ljust(28) + str(s).rjust(10) + str(p).rjust(12)
                         + ("   OK" if ok else "   اختلاف!"))
        self.log("\n".join(lines))
        return all_ok

    # ---------------- التقرير ----------------
    def log(self, msg):
        print(msg)
        self.report_lines.append(msg)

    def save_report(self, dsn_raw, ok, started):
        path = self.args.report
        with open(path, "w", encoding="utf-8") as f:
            f.write("=" * 66 + "\n")
            f.write("تقرير الترحيل: SQLite -> PostgreSQL (مشروع RelaxBo)\n")
            f.write("=" * 66 + "\n")
            f.write(f"الوقت     : {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"المصدر    : {self.args.sqlite}\n")
            f.write(f"الهدف     : {mask_dsn(dsn_raw)}\n")
            f.write(f"الوضع     : {self.args.mode}\n")
            f.write(f"المدة     : {time.time() - started:.1f} ثانية\n\n")
            f.write("\n".join(self.report_lines) + "\n\n")
            if self.warnings:
                f.write("تحذيرات:\n")
                for w in self.warnings:
                    f.write(f"  - {w}\n")
            f.write("\n")
            f.write("النتيجة النهائية: " + ("ناجح — عدد الصفوف متطابق" if ok else "راجع الاختلافات أعلاه") + "\n")
        print(f"[تقرير] حُفظ في {path}")

    # ---------------- التشغيل الكامل ----------------
    def run(self):
        started = time.time()
        self.check_source()
        self.connect_source()
        self.introspect()

        if self.args.dry_run:
            print("\n===== معاينة DDL (dry-run: لا كتابة في PostgreSQL) =====")
            for stmt in self.build_ddl():
                print(stmt + "\n")
            print(f"جداول: {len(self.tables)} | سيتم نقل البيانات ثم إنشاء الفهارس "
                  f"وإصلاح sequences {'مع' if self.args.fks else 'بدون'} FK.")
            return True

        dsn_raw = self.args.dsn or os.environ.get("DATABASE_URL") or ""
        self.connect_target()
        if self.args.mode == "full":
            self.create_tables()
        elif self.args.truncate:
            # Truncate only the explicitly selected target tables. Never use
            # CASCADE here: it can silently empty related tables outside
            # --only/--skip selection. PostgreSQL will fail safely if an
            # external FK dependency was not included in this selection.
            existing = [
                t.name for t in self.tables if self.pg_columns_of(t.name)
            ]
            truncate_sql = build_truncate_sql(existing)
            if truncate_sql:
                cur = self.dst.cursor()
                cur.execute(truncate_sql)
                # Deliberately do not commit yet: copy_table will insert all
                # selected rows in this same transaction.
        for t in self.tables:
            self.copy_table(t)
        if self.args.truncate:
            self.dst.commit()
        if self.args.mode == "full":
            self.create_indexes()
        self.add_foreign_keys()
        self.fix_sequences()
        ok = self.verify()
        self.save_report(dsn_raw, ok, started)
        self.dst.close()
        self.src.close()
        return ok


# ----------------------------------------------------------------------
def parse_args():
    p = argparse.ArgumentParser(
        description="ترحيل نسخة SQLite الاحتياطية إلى PostgreSQL (RelaxBo)")
    p.add_argument("--sqlite", default="uploaded_20261211_194059_backup_20261203_215602.db",
                   help="مسار ملف SQLite المصدر")
    p.add_argument("--dsn", default=None,
                   help='سلسلة الاتصال مثل postgresql://user:pass@host:5432/db '
                        '(أو متغير البيئة DATABASE_URL)')
    p.add_argument("--mode", choices=["full", "data-only"], default="full",
                   help="full: إنشاء الجداول ونقلها | data-only: الجداول موجودة مسبقاً")
    p.add_argument("--drop", action="store_true", help="إسقاط الجداول الموجودة قبل الإنشاء")
    p.add_argument("--truncate", action="store_true",
                   help="في data-only: تفريغ الجداول الهدف قبل النقل")
    p.add_argument("--batch", type=int, default=BATCH_DEFAULT, help="حجم دفعة الإدراج")
    p.add_argument("--only", default=None, help="قائمة جداول مفصولة بفواصل لنقلها فقط")
    p.add_argument("--skip", default=None, help="قائمة جداول مفصولة بفواصل لتجاهلها")
    p.add_argument("--fks", dest="fks", action="store_true", default=True,
                   help="إضافة قيود FOREIGN KEY بعد النقل (افتراضي)")
    p.add_argument("--no-fks", dest="fks", action="store_false", help="تخطي قيود FOREIGN KEY")
    p.add_argument("--sslmode", choices=["auto", "require", "prefer", "disable", "allow"],
                   default="auto", help="sslmode (auto = require للمضيفين البعيدين)")
    p.add_argument("--report", default="migration_report.txt", help="ملف تقرير التحقق")
    p.add_argument("--dry-run", action="store_true", help="معاينة DDL دون أي كتابة")
    args = p.parse_args()
    args.only = set(x.strip() for x in args.only.split(",")) if args.only else set()
    args.skip = set(x.strip() for x in args.skip.split(",")) if args.skip else set()
    return args


def main():
    print("=" * 66)
    print("ترحيل SQLite -> PostgreSQL — RelaxBo")
    print("=" * 66)
    m = Migrator(parse_args())
    ok = m.run()
    if not ok:
        print("\n[انتبه] هناك اختلاف في عدد الصفوف — راجع التقرير قبل تشغيل البوت.")
        sys.exit(2)


if __name__ == "__main__":
    main()
