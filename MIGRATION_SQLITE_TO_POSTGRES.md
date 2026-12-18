# دليل ترحيل نسخة SQLite الاحتياطية إلى PostgreSQL — مشروع RelaxBo

هذا الدليل ينقل ملف النسخة الاحتياطية:

```
uploaded_20261211_194059_backup_20261203_215602.db
```

(نسخة بتاريخ 2026-12-03 الساعة 21:56:02) إلى قاعدة PostgreSQL على Render، ثم يشغّل البوت عليها.

البوت يدعم PostgreSQL أصلاً (`create_tables_postgres` في `database_tables.py` وقراءة `DATABASE_URL` و`USE_POSTGRES` من البيئة)، لذا الترحيل ينتهي بتشغيل عادي دون أي تعديل على الكود.

---

## قبل البدء: ثلاث قواعد

1. **لا تلمس الملف الأصلي** — اعمل على نسخة منه طوال الوقت:

   ```bash
   cp uploaded_20261211_194059_backup_20261203_215602.db work.db
   ```

2. **تأكد أن الملف فعلاً SQLite 3 وليس نسخة مشفرة** (البوت فيه خاصية "نسخ احتياطي مشفر"):

   ```bash
   file uploaded_20261211_194059_backup_20261203_215602.db
   # المتوقع: SQLite 3.x database
   ```

   إن ظهر "data" أو شيء آخر، فهذه نسخة مشفرة: فكّ تشفيرها أولاً بأداة البوت نفسها، ثم أكمل الدليل. السكربت المرفق يتحقق من الترويسة تلقائياً ويرفض غير ذلك.

3. **أوقف البوت** قبل الترحيل حتى لا تكتب قاعدة SQLite القديمة بيانات أحدث من النسخة.

## احضار سلسلة الاتصال من Render

من لوحة Render: اختر قاعدة PostgreSQL ثم **Connect**:
- إن كنت ستشنّن الترحيل **من جهازك**: انسخ **External Database URL** — تبدأ هكذا:

  ```
  postgresql://USER:PASSWORD@dpg-xxxxxxxx.render.com:5432/relaxbodb
  ```

- إن كنت ستنفّذه **من داخل خدمة على Render نفسها**: انسخ **Internal Database URL** (أسرع).

صدّرها في الجلسة لاستخدامها في كل الأوامر:

```bash
export DATABASE_URL="postgresql://USER:PASSWORD@dpg-xxxxxxxx.render.com:5432/relaxbodb"
```

---

## المسار (1) — الموصى به: سكربت Python مع مخطط البوت نفسه

**لماذا هذا المسار أولاً؟** لأن الجداول ستُنشَأ بنفس أنواع البوت الرسمية (TIMESTAMPTZ، BOOLEAN، BIGSERIAL، الفهارس الرسمية من `COMMON_INDEXES`)، فتضمن أقصى توافق مع كود البوت الذي سيقرأها لاحقاً.

### الخطوة أ: انشئ المخطط بتشغيل البوت مرة واحدة

في مجلد المستودع (على جهازك أو خادمك):

```bash
pip install -r requirements.txt
pip install psycopg2-binary

# شغّل البوت مع توجيهه إلى PostgreSQL — سيبني كل الجداول تلقائياً
DATABASE_URL="$DATABASE_URL" USE_POSTGRES=1 python bot.py
```

راقب السجل حتى ترى إتمام إنشاء الجداول، ثم **أوقف البوت** (Ctrl+C) بعد دقيقة تقريباً. لم يعد يلزم تشغيله الآن؛ المطلوب فقط بناء المخطط.

### الخطوة ب: انقل البيانات بوضع data-only

```bash
python migrate_sqlite_to_postgres.py \
    --sqlite uploaded_20261211_194059_backup_20261203_215602.db \
    --mode data-only --dsn "$DATABASE_URL"
```

في هذا الوضع السكربت:
- يقرأ أعمدة كل جدول من PostgreSQL وينقل الأعمدة المتطابقة فقط
- يحوّل القيم تلقائياً حسب نوع العمود الهدف (مثلاً `0/1` من SQLite إلى `BOOLEAN`)
- يصحّح كل sequences بأمر `setval` على `MAX(id)`
- يقارن عدد الصفوف في كل جدول بين المصدر والهدف ويكتب التقرير

لو سبق وأدخلت بيانات تجريبية في القاعدة الهدف وأردت البدء من جديد أضف `--truncate`.

---

## المسار (2) — الوضع الكامل (قاعدة فارغة، دون تشغيل البوت)

يصلح عندما تريد نسخة PostgreSQL مستقلة سريعة بدون خطوة تشغيل البوت:

```bash
python migrate_sqlite_to_postgres.py \
    --sqlite uploaded_20261211_194059_backup_20261203_215602.db \
    --dsn "$DATABASE_URL" --drop
```

ماذا يفعل (`full`):
1. `DROP TABLE ... CASCADE` للجداول الموجودة (بسبب `--drop`)
2. يبني كل جدول بترجمة الأنواع: INT ← BIGINT، INTEGER PK ← BIGSERIAL، REAL ← DOUBLE PRECISION، BLOB ← BYTEA، TEXT ← TEXT
3. ينقل البيانات على دفعات
4. ينشئ الفهارس (بما فيها الفهارس الجزئية `WHERE ...`)
5. يضيف قيود FOREIGN KEY بعد النقل (مع تخطّي أي قيد يفشل بسبب صفوف يتيمة — يسجّله في التقرير)
6. يصحّح كل sequences
7. يقارن الأعداد ويكتب `migration_report.txt`

**تحفظ مهم:** أعمدة التواريخ تُنقل كـ `TEXT` كما هي في SQLite لضمان عدم فقدان أي قيمة، بينما مخطط البوت الرسمي يستخدم `TIMESTAMPTZ`. لذلك إن كان الهدف تشغيل البوت على القاعدة، **استخدم المسار (1)** لأنه يستخدم المخطط الرسمي مباشرة.

### خيارات مفيدة في السكربت

| الخيار | الوظيفة |
|---|---|
| `--mode data-only` | نقل البيانات إلى جداول موجودة مسبقاً (مخطط البوت) |
| `--drop` | إسقاط الجداول الموجودة قبل الإنشاء (وضع full) |
| `--truncate` | تفريغ الجداول الهدف قبل النقل (وضع data-only) |
| `--dry-run` | معاينة DDL فقط دون أي كتابة أو اتصال |
| `--only users,posts` | نقل جداول محددة فقط |
| `--skip logs` | تجاهل جداول محددة |
| `--no-fks` | تخطّي قيود FOREIGN KEY |
| `--batch 2000` | حجم دفعة الإدراج (افتراضي 1000) |
| `--report FILE` | مكان تقرير التحقق (افتراضي migration_report.txt) |

السكربت يضيف `sslmode=require` تلقائياً لأي مضيف غير محلي (Render يطلبه)، ويحوّل `postgres://` إلى `postgresql://`.

---

## المسار (3) — pgloader (أداة خارجية)

### تثبيت

```bash
# Ubuntu / Debian
sudo apt install pgloader

# macOS
brew install pgloader

# أو بدون تثبيت عبر Docker (اضبط DB vars أولاً)
```

### أمر التحويل المباشر

```bash
pgloader sqlite:///المسار_الكامل/uploaded_20261211_194059_backup_20261203_215602.db \
        "postgresql://USER:PASSWORD@dpg-xxxxxxxx.render.com:5432/relaxbodb?sslmode=require"
```

### عبر Docker (بدون تثبيت)

```bash
docker run --rm --network host -v "$PWD":/data dimitri/pgloader \
    pgloader sqlite:///data/uploaded_20261211_194059_backup_20261203_215602.db \
             "postgresql://USER:PASSWORD@dpg-xxxxxxxx.render.com:5432/relaxbodb?sslmode=require"
```

### عبر ملف أوامر (تحكم أدق)

احفظ هذا في `migrate.load` ثم نفّذ `pgloader migrate.load`:

```common-lisp
LOAD DATABASE
     FROM sqlite:///data/uploaded_20261211_194059_backup_20261203_215602.db
     INTO postgresql://USER:PASSWORD@dpg-xxxxxxxx.render.com:5432/relaxbodb

  WITH include drop, create tables, create indexes,
       reset sequences, foreign keys

  SET work_mem to '64MB', maintenance_work_mem to '128MB';
```

**ملاحظات على pgloader:**
- `reset sequences` ضرورية ليعمل auto-increment بعد الترحيل (وبدونها الإدراج القادم يفشل بتكرار المفاتيح).
- `foreign keys` تضيف القيود بعد النقل.
- pgloader يبني أنواعه الخاصة به؛ لمطابقة مخطط البوت الحرفي استخدم المسار (1).
- بعد الترحيل قارن الأعداد يدوياً (القسم التالي) لأن pgloader لا يكتب تقرير مقارنة لكل جدول.

---

## التحقق بعد الترحيل (أي مسار اخترت)

```bash
# الجداول
psql "$DATABASE_URL" -c "\dt"

# عدد الصفوف في أهم الجداول (قارنها مع الأعداد في migration_report.txt)
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM users;"
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM user_channels;"
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM posts;"
psql "$DATABASE_URL" -c "SELECT COUNT(*) FROM subscriptions;"

# حالة sequences: يجب أن يكون last_value = أكبر id في الجدول
psql "$DATABASE_URL" -c "SELECT sequencename, last_value FROM pg_sequences;"

# فحص عيّنة بيانات
psql "$DATABASE_URL" -c "SELECT user_id, username, join_date FROM users LIMIT 5;"
```

عبارات فحص سريعة داخل SQLite للمقارنة (لو أردت تثبيت الأعداد من المصدر):

```bash
sqlite3 uploaded_20261211_194059_backup_20261203_215602.db \
  "SELECT 'users', COUNT(*) FROM users UNION ALL SELECT 'posts', COUNT(*) FROM posts;"
```

---

## تشغيل البوت على PostgreSQL بعد نجاح الترحيل

أضف في `.env`:

```ini
DATABASE_URL=postgresql://USER:PASSWORD@dpg-xxxxxxxx.render.com:5432/relaxbodb
USE_POSTGRES=1
```

ثم شغّل البوت كالمعتاد (`python bot.py`). إن ظهر أي خطأ عمود ناقص/زائد فهذا يعني أن النسخة أقدم من مخطط الإصدار الحالي — migrations البوت (`database_migrations.py`) تعالج الفروق تلقائياً عند الإقلاع.

## تحذيرات أخيرة

1. **تاريخ النسخة**: الملف من 2026-12-03 — أي بيانات كتبها البوت بعد هذا التاريخ في القاعدة القديمة لن تظهر. إن أردت أحدث نسخة، خذ نسخة احتياطية جديدة قبل الترحيل.
2. **التحقق قبل الحذف**: لا تحذف ملف `.db` القديم ولا تعطّل النسخ الاحتياطية قبل أن يعمل البوت بضعة أيام على PostgreSQL دون مشاكل.
3. **روابط داخلية/خارجية**: على Render، البوت داخل نفس الشبكة يجب أن يستخدم **Internal Database URL** (أسرع وأكثر أماناً) في `.env`، بينما الترحيل من جهازك يحتاج **External URL**.
4. **فروق الأنواع**: في وضع `full` تُنقل التواريخ كـ TEXT (المسار (1) يتفادى هذه المشكلة بمخطط البوت الرسمي).

---

## ملفات هذا الدليل

| الملف | الوظيفة |
|---|---|
| `migrate_sqlite_to_postgres.py` | سكربت الترحيل (المساران 1 و2) مع تقرير تحقق لكل جدول |
| `pgloader_commands.sh` | أوامر pgloader الجاهزة (المسار 3) |
| `MIGRATION_SQLITE_TO_POSTGRES.md` | هذا الدليل |
