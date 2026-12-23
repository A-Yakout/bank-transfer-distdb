# شرح البروجكت سطر بسطر

الملف ده بيشرح كل ملف في البروجكت بالترتيب اللي الداتا بتمشي فيه: الكلاستر، بعده HAProxy، بعده الـ schema، بعده كود Python، وفي الآخر الاختبارات.

## 0. الصورة الكبيرة

```
سكربت الاختبار / curl  ->  API (بورت 8000)  ->  HAProxy (بورت 26257)  ->  roach1 أو roach2 أو roach3
```

- التلات نودز `roach1/2/3` هم قاعدة البيانات. كل نود عنده نسخة من كل الداتا (replication factor = 3 وده الافتراضي في CockroachDB).
- أي كتابة لازم توافق عليها أغلبية النسخ (2 من 3). ده شغل خوارزمية Raft. عشان كده لو نود واحد وقع، الاتنين الباقيين أغلبية ويكملوا. لو اتنين وقعوا، القاعدة تقف عن الكتابة عشان تحمي الداتا.
- التطبيق مايعرفش النودز أصلًا. هو بيكلم HAProxy بس، و HAProxy هو اللي يختار نود حي.

---

## 1. `docker-compose.yml` (من تمبلت الكورس)

الملف ده بيوصف 5 containers يشتغلوا بأمر واحد.

```yaml
roach1:
  image: cockroachdb/cockroach:v23.1.28
  hostname: roach1
  command: start --insecure --join=roach1,roach2,roach3 --advertise-addr=roach1
  ports:
    - "26258:26257"
    - "8080:8080"
  volumes:
    - roach1-data:/cockroach/cockroach-data
```

| السطر | معناه |
|---|---|
| `image` | نسخة CockroachDB اللي Docker هيحملها. v23.1 زي ما المطلوب |
| `hostname: roach1` | اسم النود جوه شبكة Docker. النودز و HAProxy بيوصلوا لبعض بالاسم ده |
| `start` | شغّل نود قاعدة بيانات |
| `--insecure` | من غير تشفير ولا باسورد. مقبول في بروجكت تعليمي، ممنوع في production |
| `--join=roach1,roach2,roach3` | عناوين الزمايل. كل نود بيدور عليهم عشان يكوّنوا كلاستر واحد |
| `--advertise-addr=roach1` | العنوان اللي النود بيقول للباقيين "كلموني عليه" |
| `"26258:26257"` | الشمال بورت على جهازك، اليمين بورت جوه الـ container. 26257 هو بورت SQL. فتحناه على 26258 للـ debugging بس |
| `"8080:8080"` | صفحة الـ Admin UI بتاعة CockroachDB |
| `volumes` | الداتا تتخزن في volume، فلو الـ container وقف ورجع الداتا تفضل موجودة |

`roach2` و `roach3` نفس الكلام ببورتات مختلفة على جهازك (26259/8081 و 26260/8082).

```yaml
init:
  command: init --insecure --host=roach1
  restart: "no"
```

النودز لما بتقوم بتفضل مستنية. أمر `init` بيتبعت مرة واحدة بس في عمر الكلاستر ويقولهم "ابدأوا". `restart: "no"` عشان مايتكررش.

```yaml
haproxy:
  image: haproxy:3.4
  ports:
    - "26257:26257"
    - "8404:8404"
  volumes:
    - ./haproxy/haproxy.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro
```

HAProxy واخد بورت 26257 على جهازك، يعني التطبيق لما يتصل بـ `localhost:26257` بيكلم HAProxy مش نود. 8404 صفحة الإحصائيات. سطر `volumes` بيدخّل ملف الإعدادات بتاعنا جوه الـ container (`ro` = قراءة فقط).

---

## 2. `haproxy/haproxy.cfg` (من التمبلت)

```
defaults
  mode tcp
  timeout connect 10s
  timeout client  10m
  timeout server  10m
  timeout check   5s
  option clitcpka
```

- `mode tcp`: HAProxy بيعدّي البايتات زي ما هي من غير ما يفهمها. لازم، لأن بروتوكول SQL مش HTTP.
- `timeout connect`: أقصى وقت لفتح اتصال بنود.
- `timeout client/server 10m`: الاتصال الساكت يتقفل بعد 10 دقايق.
- `timeout check`: أقصى وقت لرد فحص الصحة.
- `option clitcpka`: يبعت TCP keepalive للعميل عشان الاتصالات الميتة تتكشف.

```
resolvers docker
  nameserver dns 127.0.0.11:53
  hold valid 1s
```

`127.0.0.11` هو الـ DNS الداخلي بتاع Docker. بيخلي HAProxy يحوّل اسم `roach2` لعنوان IP، ويعيد السؤال كل ثانية عشان لو النود رجع بعنوان جديد.

```
frontend cockroach_sql
  bind :26257
  default_backend cockroach_nodes
```

الـ frontend هو الباب: استقبل على 26257 وابعت لمجموعة `cockroach_nodes`.

```
backend cockroach_nodes
  balance roundrobin
  option httpchk
  http-check send meth GET uri /health?ready=1
  http-check expect status 200
  default-server inter 2s fall 2 rise 2 resolvers docker init-addr libc,none
  server roach1 roach1:26257 check port 8080
  server roach2 roach2:26257 check port 8080
  server roach3 roach3:26257 check port 8080
```

| السطر | معناه |
|---|---|
| `balance roundrobin` | كل اتصال جديد يروح للنود اللي عليه الدور: 1، 2، 3، 1... ده اللي بيوزع الحمل |
| `option httpchk` + `http-check send` | فحص الصحة: اسأل كل نود على `/health?ready=1` (endpoint جاهز في CockroachDB) |
| `http-check expect status 200` | النود سليم لو رد 200 |
| `inter 2s` | افحص كل ثانيتين |
| `fall 2` | فحصين فاشلين ورا بعض = النود ميت، شيله من التوزيع (حوالي 4 ثواني) |
| `rise 2` | فحصين ناجحين = رجّعه |
| `init-addr libc,none` | لو اسم نود مش موجود وقت التشغيل، اشتغل برضه وماتقعش |
| `check port 8080` | الفحص بيتعمل على بورت 8080 (HTTP) مش بورت SQL |

**ده هو الـ connection failover من ناحية الشبكة.** الناحية التانية في `db.py`.

آخر جزء (`frontend stats`) بيفتح صفحة على 8404 توريك كل نود أخضر ولا أحمر وكام اتصال راحله.

---

## 3. `db/schema.sql`

### جدول customers

```sql
CREATE TABLE IF NOT EXISTS customers (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name       VARCHAR(100) NOT NULL,
    email      VARCHAR(255) NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

- `IF NOT EXISTS`: لو شغلت الملف مرتين مايديش خطأ.
- `id UUID ... DEFAULT gen_random_uuid()`: **أهم قرار في التصميم.** في قاعدة موزعة الجدول بيتقسم لـ ranges متوزعة على النودز حسب ترتيب الـ primary key. لو الـ id رقم متسلسل (1، 2، 3...) كل الصفوف الجديدة هتروح لآخر range، يعني نود واحد شايل كل الكتابة (hotspot). الـ UUID عشوائي، فالكتابة بتتوزع **لما الجدول يبقى أكتر من range**. جداولنا صغيرة، فقسمناها بإيدينا في `db/split.sql`.
- `UNIQUE` على الإيميل: مايتكررش، والقاعدة هي اللي بتضمن ده مهما كان النود.
- `TIMESTAMPTZ`: وقت بالـ timezone. `DEFAULT now()` يتملي لوحده.

### جدول accounts

```sql
customer_id UUID NOT NULL REFERENCES customers (id),
balance     DECIMAL(15, 2) NOT NULL DEFAULT 0 CHECK (balance >= 0),
```

- `REFERENCES customers (id)`: foreign key. ماينفعش حساب لعميل مش موجود.
- `DECIMAL(15, 2)`: 15 رقم منهم 2 بعد العلامة. الفلوس عمرها ماتتخزن `FLOAT` لأن الـ float بيقرّب (0.1 + 0.2 ≠ 0.3).
- `CHECK (balance >= 0)`: خط الدفاع الأخير. حتى لو في الكود bug، القاعدة هترفض أي رصيد بالسالب.

### جدول transfers

```sql
id           UUID PRIMARY KEY,
from_account UUID NOT NULL REFERENCES accounts (id),
to_account   UUID NOT NULL REFERENCES accounts (id),
amount       DECIMAL(15, 2) NOT NULL CHECK (amount > 0),
CHECK (from_account <> to_account)
```

- `id UUID PRIMARY KEY` **من غير DEFAULT**، وده مقصود. الـ id بييجي من العميل (الـ Idempotency-Key). ولأن الـ primary key مايتكررش، نفس الطلب لو اتبعت مرتين مستحيل يعمل تحويلين. ده أساس الـ idempotency.
- `CHECK (amount > 0)`: مفيش تحويل بصفر أو بالسالب.
- `CHECK (from_account <> to_account)`: ماتحولش لنفسك.

### الـ indexes

```sql
CREATE INDEX IF NOT EXISTS accounts_customer_idx ON accounts (customer_id);
CREATE INDEX IF NOT EXISTS transfers_from_idx ON transfers (from_account, created_at DESC);
CREATE INDEX IF NOT EXISTS transfers_to_idx ON transfers (to_account, created_at DESC)
```

فهارس عشان البحث بـ "حسابات عميل معين" أو "تحويلات حساب معين مرتبة بالأحدث" مايعملش scan للجدول كله.

### العلاقات (ERD)

- customer واحد له حسابات كتير (1:N).
- account واحد بيظهر في تحويلات كتير، مرة كمُرسِل ومرة كمستقبِل (علاقتين 1:N مع transfers).

---

## 4. `db/seed.sql`

5 عملاء و10 حسابات، كل حساب فيه 1000، الإجمالي 10000.

- الـ ids ثابتة ومكتوبة بإيدينا عشان الاختبارات تبقى متكررة.
- `ON CONFLICT (id) DO NOTHING`: لو الصف موجود قبل كده سيبه. يعني الملف نفسه idempotent.

الرقم 10000 مهم: التحويلات بتنقل فلوس بس، ماتخلقش ولا تحرق. فبعد أي اختبار الإجمالي لازم يفضل 10000. ده الـ invariant اللي بنثبت بيه إن السيستم صح.

---

## 5. `app/db.py` (قلب المتطلبات)

```python
DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://root@localhost:26257/defaultdb?sslmode=disable",
)
```

عنوان الاتصال. `os.getenv` بياخده من متغير بيئة لو موجود، وإلا القيمة الافتراضية: يوزر `root`، على `localhost:26257` (HAProxy)، قاعدة `defaultdb`، من غير SSL. البادئة `postgresql://` لأن CockroachDB بيتكلم نفس بروتوكول PostgreSQL، وعشان كده مكتبة `psycopg` بتشتغل معاه.

```python
pool = ConnectionPool(
    DSN,
    min_size=2,
    max_size=20,
    max_lifetime=60,
    check=ConnectionPool.check_connection,
    kwargs={"row_factory": dict_row},
    open=False,
)
```

الـ pool مجموعة اتصالات مفتوحة جاهزة، بدل ما نفتح اتصال جديد لكل طلب (وده بطيء).

| الباراميتر | معناه |
|---|---|
| `min_size=2` | دايمًا خلي اتصالين جاهزين على الأقل |
| `max_size=20` | أقصى حد 20 اتصال. ولأن HAProxy بيوزع roundrobin، الـ 20 بيتوزعوا على التلات نودز |
| `max_lifetime=60` | أي اتصال عمره 60 ثانية يتقفل ويتفتح غيره. فايدته: لما نود يرجع بعد وقوعه، الاتصالات الجديدة ترجع تروحله |
| `check=...check_connection` | قبل ما الـ pool يدي اتصال للكود، يجربه. لو ميت (النود وقع) يرميه ويجيب غيره |
| `row_factory: dict_row` | الصف يرجع dict (`row["balance"]`) بدل tuple (`row[2]`) |
| `open=False` | ماتفتحش دلوقتي، استنى `open_pool()` |

```python
def open_pool():
    pool.open(wait=True, timeout=30)
```

يفتح الـ pool ويستنى لحد 30 ثانية لحد ما الاتصالات الأولى تجهز.

```python
RETRYABLE = (
    errors.SerializationFailure,
    psycopg.OperationalError,
    psycopg.InterfaceError,
)
```

الأخطاء اللي ينفع نعيد المحاولة بعدها:

- `SerializationFailure` (كود 40001): CockroachDB شغال بمستوى عزل SERIALIZABLE، يعني النتيجة لازم تبقى كأن الـ transactions اتنفذت واحدة ورا التانية. لو اتنين لمسوا نفس الحساب في نفس اللحظة ومينفعش يترتبوا، واحدة منهم تترفض بالخطأ ده. ده مش bug، ده القاعدة بتقولك "حاول تاني".
- `OperationalError` و `InterfaceError`: الاتصال اتقطع، وده اللي بيحصل لما نود يقع.

### دالة `run_transaction`

```python
def run_transaction(fn, max_retries=8, base_delay=0.05, max_delay=2.0):
    attempt = 0
    while True:
        try:
            with pool.connection() as conn:
                with conn.transaction():
                    return fn(conn)
```

- `fn`: دالة بنبعتها فيها شغل الـ transaction. `run_transaction` مسؤولة عن التشغيل والإعادة.
- `while True`: لف لحد ما تنجح أو المحاولات تخلص.
- `with pool.connection() as conn`: خد اتصال من الـ pool، ورجّعه تلقائيًا في الآخر.
- `with conn.transaction()`: يبعت `BEGIN`. لو البلوك خلص سليم يبعت `COMMIT`. لو حصل exception يبعت `ROLLBACK` وكل اللي اتعمل يتلغي.
- `return fn(conn)`: نفّذ الشغل ورجّع نتيجته. الـ COMMIT بيحصل وإحنا خارجين من الـ `with`.

```python
        except RETRYABLE as e:
            attempt += 1
            if attempt > max_retries:
                raise
            print(f"[retry {attempt}/{max_retries}] {type(e).__name__}: {e}")
            delay = min(max_delay, base_delay * (2 ** attempt))
            time.sleep(random.uniform(0, delay))
```

- لو الخطأ من النوع اللي ينفع يتعاد: زوّد العداد.
- لو عدّينا 8 محاولات: `raise` يطلّع الخطأ (والـ API يرد 503).
- `print`: يطبع في تيرمنال الـ API. دي السطور اللي هتصورها في الريبورت كدليل على الـ retry.
- `delay = min(2.0, 0.05 * 2**attempt)`: **exponential backoff**. الانتظار بيتضاعف: 0.1، 0.2، 0.4، 0.8... وبحد أقصى ثانيتين.
- `random.uniform(0, delay)`: **jitter**. ننام وقت عشوائي بين صفر والـ delay. من غيره، كل اللي اتخانقوا هيصحوا في نفس اللحظة ويتخانقوا تاني.
- بعد النوم الـ `while` يلف: اتصال جديد (ممكن على نود تاني) و transaction جديدة من الأول.

أي خطأ تاني (زي "الرصيد مش كفاية") مش في `RETRYABLE` فبيطلع على طول من غير إعادة، لأن الإعادة مش هتغير حاجة.

**الخلاصة:** الدالة دي بتحقق متطلبين: retry on failed serialization، ونص الـ connection failover.

---

## 6. `app/init_db.py`

سكربت بيتشغل مرة واحدة يعمل الجداول ويحط الداتا.

```python
DB_DIR = pathlib.Path(__file__).resolve().parent.parent / "db"
```

مسار فولدر `db`: من مكان الملف ده (`app/init_db.py`) اطلع فولدرين وادخل `db`. كده السكربت يشتغل من أي مكان.

```python
def connect_with_wait(timeout=60):
    deadline = time.time() + timeout
    while True:
        try:
            return psycopg.connect(DSN, autocommit=True)
        except psycopg.OperationalError as e:
            if time.time() > deadline:
                raise
            time.sleep(2)
```

الكلاستر بياخد كام ثانية بعد `docker compose up`. الدالة بتحاول تتصل كل ثانيتين لحد دقيقة. `autocommit=True` يعني كل جملة transaction لوحدها، وده الأنسب لجمل `CREATE TABLE`.

```python
def run_sql_file(conn, filename):
    text = (DB_DIR / filename).read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not line.strip().startswith("--")]
    statements = [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
    for statement in statements:
        conn.execute(statement)
```

1. اقرا الملف كله كنص.
2. شيل سطور الكومنتات (اللي بتبدأ بـ `--`).
3. قسّم النص على `;` عشان كل جملة SQL تبقى لوحدها، وشيل الفاضي.
4. نفّذ جملة جملة.

آخر جزء بينفذ `schema.sql` وبعده `seed.sql` ويطبع عدد الحسابات والإجمالي للتأكيد.

---

## 7. `app/api.py`

### الأخطاء

```python
class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message
```

نوع خطأ خاص بينا معناه "الطلب نفسه فيه مشكلة" ومعاه كود HTTP ورسالة. مش في `RETRYABLE` فعمره مايتعاد.

```python
@app.errorhandler(ApiError)
def handle_api_error(e):
    return jsonify(error=e.message), e.status
```

لما أي `ApiError` يطلع من أي مكان، Flask ينادي الدالة دي ويحوله لرد JSON بالكود المناسب.

```python
@app.errorhandler(Exception)
def handle_unexpected_error(e):
    return jsonify(error=f"{type(e).__name__}: {e}"), 503
```

أي خطأ تاني (غالبًا `run_transaction` استسلمت بعد 8 محاولات) يرد 503 "الخدمة مش متاحة مؤقتًا". العميل لما يشوف 5xx يعيد الإرسال بنفس الـ key.

### الدوال المساعدة

- `parse_uuid(value, field)`: يحوّل النص لـ UUID. لو مش صالح يرمي 400.
- `parse_amount(value, field, allow_zero)`:
  - `Decimal(str(value))`: حوّل لـ Decimal (مش float، عشان الدقة).
  - `is_finite()`: يرفض `NaN` و `Infinity`.
  - يرفض السالب، ويرفض الصفر إلا لو `allow_zero` (الرصيد الافتتاحي ممكن صفر، التحويل لأ).
  - `amount != amount.quantize(Decimal("0.01"))`: `quantize` بيقرّب لخانتين. لو الناتج اختلف عن الأصل يبقى في أكتر من خانتين، نرفض.
- `json_body()`: يقرا الـ JSON. `silent=True` يرجّع `None` بدل ما يرمي خطأ، وإحنا نرد 400 مفهومة.
- `to_json(row)`: الـ UUID والـ Decimal والتاريخ مش أنواع JSON، فبنحوّل كل القيم لنصوص. الفلوس كنص مقصودة عشان ماتتقرّبش.
- `current_node(conn)`: بينفذ `SELECT crdb_internal.node_id()`، دالة في CockroachDB بترجع رقم النود اللي الاتصال ده واصل له. بنرجّعه في الرد عشان الـ load test يعد كل نود خدم كام طلب، وده دليل "كل النودز مستخدمة".

### `GET /health`

يرجع `{"status": "ok", "node": 2}`. لو ناديته كذا مرة هتلاقي رقم النود بيتغير.

### `POST /customers`

```python
customer_id = uuid.uuid4()

def tx(conn):
    conn.execute(
        "INSERT INTO customers (id, name, email) VALUES (%s, %s, %s) "
        "ON CONFLICT (id) DO NOTHING",
        (customer_id, name, email),
    )
    row = conn.execute("SELECT * FROM customers WHERE id = %s", (customer_id,)).fetchone()
    return row, current_node(conn)
```

- `uuid.uuid4()` **برّه** دالة `tx`. دي نقطة دقيقة ومهمة. تخيل: الـ INSERT اتنفذ، والـ COMMIT اتبعت، والاتصال اتقطع قبل ما الرد يوصل. إحنا مش عارفين الـ COMMIT نجح ولا لأ (ده اسمه ambiguous commit). `run_transaction` هتعيد `tx`. لو الـ id بيتولد جوه `tx` كان هيتولد id جديد وممكن يبقى عندنا صفين. لأنه برّه، الإعادة بتستخدم نفس الـ id.
- `ON CONFLICT (id) DO NOTHING`: لو الـ id موجود (يعني المحاولة الأولى كانت نجحت فعلًا) ماتعملش حاجة ومترميش خطأ.
- `%s`: مكان القيم. `psycopg` بيحطها بأمان، ودي الحماية من SQL injection. عمرنا مانركّب SQL بـ f-string.
- بعدها نقرا الصف ونرجّعه مع رقم النود.

```python
try:
    row, node = db.run_transaction(tx)
except errors.UniqueViolation:
    raise ApiError(409, "email already registered")
return jsonify(to_json(row) | {"node": node}), 201
```

لو الإيميل متكرر القاعدة ترمي `UniqueViolation` ونحوله لـ 409. `a | b` بيدمج dictين. 201 = Created.

### `POST /accounts`

نفس النمط بالظبط: id برّه، `ON CONFLICT DO NOTHING`. لو `customer_id` مش موجود القاعدة ترمي `ForeignKeyViolation` ونرد 404.

### `GET /accounts` و `GET /accounts/<id>`

قراءة عادية جوه `run_transaction` عشان حتى القراءة تستفيد من الـ retry والـ failover. `lambda conn: ...` دالة صغيرة من غير اسم، بدل ما نكتب `def`.

### `POST /transfers` (أهم دالة في البروجكت)

```python
key = request.headers.get("Idempotency-Key")
if not key:
    raise ApiError(400, "Idempotency-Key header is required")
transfer_id = parse_uuid(key, "Idempotency-Key")
```

العميل لازم يبعت header فيه UUID هو اللي يولّده. ده هيبقى الـ primary key للتحويل. بعدها بنقرا ونتحقق من `from_account` و `to_account` و `amount`، ونرفض لو الحسابين نفس الحساب.

**الخطوة 1: احجز رقم التحويل**

```python
inserted = conn.execute(
    "INSERT INTO transfers (id, from_account, to_account, amount) "
    "VALUES (%s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id",
    (transfer_id, from_account, to_account, amount),
).fetchone()
```

- لو الـ id جديد: الصف يتضاف و `RETURNING id` يرجّع صف، يعني `inserted` فيه قيمة.
- لو الـ id موجود: مفيش إضافة ومفيش صف راجع، يعني `inserted is None`.

كده عرفنا بجملة واحدة: الطلب ده جديد ولا مكرر.

**لو مكرر:**

```python
if inserted is None:
    existing = conn.execute("SELECT * FROM transfers WHERE id = %s", (transfer_id,)).fetchone()
    same_request = (existing["from_account"] == from_account
                    and existing["to_account"] == to_account
                    and existing["amount"] == amount)
    if not same_request:
        raise ApiError(422, "Idempotency-Key was already used for a different transfer")
    return existing, node, True
```

نجيب التحويل المخزن. لو بياناته غير اللي جاية دلوقتي يبقى العميل استخدم نفس الـ key لطلب مختلف، وده خطأ منه (422). لو نفس البيانات نرجّع المخزن ومعاه `True` (replayed). **الأرصدة ماتتلمسش.**

**الخطوة 2: الخصم**

```python
debited = conn.execute(
    "UPDATE accounts SET balance = balance - %s "
    "WHERE id = %s AND balance >= %s RETURNING balance",
    (amount, from_account, amount),
).fetchone()
if debited is None:
    raise ApiError(409, "insufficient funds")
```

- الفحص والخصم في **جملة واحدة**: "اخصم بشرط إن الرصيد يكفي". لو عملناها `SELECT` وبعده `UPDATE` في الكود، ممكن حد تاني يخصم بين الجملتين.
- لو الرصيد مايكفيش، الشرط مايتحققش، مفيش صف يتعدل، و `debited` يبقى `None`.
- الـ `raise` جوه الـ transaction بيخلي `conn.transaction()` يعمل ROLLBACK، فصف التحويل اللي اتضاف في الخطوة 1 بيتلغي كمان.

**الخطوة 3: الإضافة**

```python
conn.execute("UPDATE accounts SET balance = balance + %s WHERE id = %s", (amount, to_account))
```

التلات خطوات جوه transaction واحدة، يعني **atomic**: يا كلهم يحصلوا يا ولا واحدة. مستحيل الفلوس تتخصم وماتتضافش، حتى لو النود وقع في النص.

**برّه `tx`:**

```python
try:
    transfer, node, replayed = db.run_transaction(tx)
except errors.ForeignKeyViolation:
    raise ApiError(404, "from_account or to_account does not exist")
status = 200 if replayed else 201
```

لو حساب مش موجود، الـ INSERT في الخطوة 1 يخالف الـ foreign key ونرد 404. الرد 201 لو التحويل اتنفذ دلوقتي، و200 لو مكرر.

**إزاي التلات متطلبات بيشتغلوا مع بعض هنا:**

1. تحويلين على نفس الحساب في نفس اللحظة: واحد ينجح والتاني ياخد 40001، و `run_transaction` تعيده.
2. الإعادة بتشغّل `tx` من الأول. لو المحاولة الأولى ماكانتش اتثبتت، الـ INSERT ينجح والتحويل يتم. لو كانت اتثبتت فعلًا، الـ INSERT مايضيفش، وندخل فرع "مكرر".
3. لو النود وقع في النص: الاتصال يتقطع، `OperationalError`، إعادة على اتصال جديد HAProxy يوديه لنود حي، ونفس منطق رقم 2 يحمينا من الخصم مرتين.

### `GET /stats`

يرجع عدد الحسابات، مجموع الأرصدة، وعدد التحويلات. `COALESCE(sum(balance), 0)` معناها لو مفيش حسابات رجّع 0 بدل NULL. الاختبارات بتناديه قبل وبعد.

### التشغيل

```python
if __name__ == "__main__":
    db.open_pool()
    app.run(host="0.0.0.0", port=8000, threaded=True)
```

- `if __name__ == "__main__"`: الكود ده يشتغل بس لو شغلت الملف مباشرة.
- `threaded=True`: كل طلب HTTP في thread لوحده، فالطلبات تتنفذ في نفس الوقت فعلًا وتتخانق جوه القاعدة. من غيره مش هنشوف أي retry.

---

## 8. الاختبارات (`loadtest/`)

### `common.py`

- `call(method, path, retries=5, **kwargs)`: يبعت طلب HTTP. لو الـ API مش بيرد أو رد 5xx يستنى شوية ويعيد لحد 5 مرات. ده بيمثّل العميل الحقيقي اللي بيعيد الإرسال، وعشان كده الـ Idempotency-Key ضروري.
- `get_stats()`: ينادي `/stats`.
- `percentile(sorted_values, p)`: القيمة اللي p% من القياسات أقل منها. p95 = 95% من الطلبات أسرع من الرقم ده.

### `idempotency_test.py`

1. يختار أغنى حساب كمُرسِل وأي حساب تاني كمستقبِل.
2. يولّد key **واحد**.
3. `ThreadPoolExecutor(max_workers=20)` يبعت **نفس الطلب 20 مرة في نفس اللحظة**.
4. `Counter` يعد أكواد الردود.
5. النجاح: رد واحد 201 و19 رد 200، والمُرسِل نقص 10 بالظبط والمستقبِل زاد 10 بالظبط.

### `concurrent_inserts.py` (مطلوب: "multiple insertions at the same time")

1. يعمل عميل جديد.
2. 30 thread يعملوا 300 حساب في نفس الوقت. `executor.map` بيشغّل الدالة على كل عنصر بالتوازي.
3. `ids = {...}` مجموعة (set) فالمكرر بيتشال، وبكده نتأكد إن كل الـ ids مختلفة.
4. النجاح: المطلوب = اللي اتعمل = الـ ids الفريدة = الزيادة الفعلية في القاعدة.
5. يطبع كل نود استقبل كام insert.

### `load_test.py`

- `argparse`: يقرا `--workers` (عدد الـ threads)، `--duration` (المدة بالثواني)، `--duplicates` (نسبة الطلبات اللي تتبعت مرتين، الافتراضي 10%).
- `lock = threading.Lock()`: الـ threads كلها بتكتب في نفس العدادات. `with lock:` يخلي واحد بس يعدّل في اللحظة.
- `stop_at`: وقت النهاية.

`send_transfer`:

1. `random.sample(accounts, 2)`: حسابين مختلفين عشوائي.
2. key جديد ومبلغ عشوائي من 0.01 لـ 50.00.
3. يقيس الوقت قبل وبعد الطلب (latency).
4. يصنّف النتيجة: `failed` (5xx بعد كل المحاولات)، `insufficient` (409)، `ok` (200/201)، ويسجل رقم النود.
5. بنسبة 10% يبعت **نفس الطلب تاني بنفس الـ key**، ولازم الرد يبقى 200 و `replayed: true`. لو لأ يتسجل `duplicates_wrong`.

`worker`: يفضل يبعت لحد ما الوقت يخلص.

`progress`: thread في الخلفية يطبع كل ثانيتين العدادات وتوزيع النودز **في آخر ثانيتين بس**. لما توقّع نود هتشوف رقمه اختفى من السطر ده والباقي مكمل.

بعد الانتهاء يطبع:

- عدد الطلبات والـ throughput (طلب/ثانية).
- latency: p50، p95، p99.
- عدد ونسبة التحويلات لكل نود.
- تلات فحوصات:
  1. **إجمالي الأرصدة قبل = بعد**: مفيش فلوس اتخلقت ولا ضاعت.
  2. **عدد التحويلات الجديدة في القاعدة = عدد الطلبات الناجحة**: مفيش تحويل اتنفذ مرتين ومفيش واحد ضاع.
  3. **كل المكررات اترد عليها replayed**.

لو التلاتة PASS بعد ما وقّعت نود في النص، يبقى كل متطلبات البروجكت اتثبتت.
