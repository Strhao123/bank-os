import csv, hmac, io, json, math, mimetypes, os, re, secrets, shutil, sqlite3, tempfile, threading, time, urllib.error, urllib.request, uuid, zipfile
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit
from flask import Flask, Response, jsonify, redirect, render_template, request, send_file, send_from_directory, session, url_for

def _load_dotenv(path):
    """本地运行时读取项目根目录的 .env（存在才读，且不覆盖已有的系统环境变量）。"""
    if not os.path.isfile(path):
        return
    try:
        with open(path, 'r', encoding='utf-8-sig') as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                if line.startswith('export '):
                    line = line[7:].strip()
                key, value = line.split('=', 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                    value = value[1:-1]
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        pass


APP_DIR = os.path.dirname(os.path.abspath(__file__))
_load_dotenv(os.path.join(APP_DIR, '.env'))
DATA_DIR = os.environ.get('DATA_DIR', os.path.join(APP_DIR, 'data'))
DB_PATH = os.path.join(DATA_DIR, 'ledger.db')
COVER_DIR = os.path.join(APP_DIR, 'static', 'uploads', 'covers')
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(COVER_DIR, exist_ok=True)

# ---------- 时区 ----------
# 宿主机（或服务器）默认可能是 UTC。账本是给一个人用的本地应用，
# 「今天」「本月」和账单的创建时间都必须是本地时间，所以这里显式钉住时区，
# 不依赖系统时区设置——否则会比北京时间慢 8 小时。
#
# 注意：只在 POSIX 上改进程时区。Windows 的 C 运行时解析不了 "Asia/Shanghai"
# 这种 IANA 名称，设了反而会把本地时间当成 UTC；而 Windows 主机本身就是本地
# 时区，不需要动。
APP_TZ = os.environ.get('APP_TZ', 'Asia/Shanghai')
if os.name == 'posix' and hasattr(time, 'tzset'):
    os.environ['TZ'] = APP_TZ
    try:
        time.tzset()
    except OSError:
        pass


def _resolve_tz(name):
    """解析时区。

    优先用 IANA 时区数据（系统自带 tzdata，Windows 装了 tzdata 包也行）；
    拿不到就退回内置的固定偏移表，保证「无论跑在哪」换算结果都一样。
    既没有时区数据、又不在固定偏移表里时才退回系统本地时区。
    """
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        pass
    fixed = _FIXED_UTC_OFFSET.get(name)
    if fixed is not None:
        return timezone(timedelta(hours=fixed))
    return None


# 常见无夏令时的时区，作为 zoneinfo 不可用时的确定性兜底
_FIXED_UTC_OFFSET = {
    'Asia/Shanghai': 8, 'Asia/Chongqing': 8, 'Asia/Harbin': 8,
    'Asia/Hong_Kong': 8, 'Asia/Macau': 8, 'Asia/Taipei': 8,
    'Asia/Singapore': 8, 'UTC': 0, 'Etc/UTC': 0,
}

LOCAL_TZ = _resolve_tz(APP_TZ)

# Windows 注册表里 .js 可能被登记成 text/plain，浏览器会拒绝执行脚本。
# 显式声明前端资源的 MIME，避免静态文件在部分机器上直接失效。
for _ext, _type in (('.js', 'application/javascript'), ('.mjs', 'application/javascript'),
                    ('.css', 'text/css'), ('.json', 'application/json'),
                    ('.webmanifest', 'application/manifest+json'),
                    ('.svg', 'image/svg+xml'), ('.webp', 'image/webp'),
                    ('.woff2', 'font/woff2')):
    mimetypes.add_type(_type, _ext)

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 64 * 1024 * 1024
# 本地单人应用：模板改动立即生效，避免“改了页面没变化”的排查成本
app.config['TEMPLATES_AUTO_RELOAD'] = True

# ---------- 访问密码 ----------
# 密码与密钥都可通过环境变量覆盖；未配置时使用默认密码 123456。
ACCESS_PASSWORD = os.environ.get('APP_PASSWORD', '123456')


def load_secret_key():
    """优先用环境变量；否则在 data/ 下生成并复用，保证重启后登录状态仍然有效。"""
    env_key = os.environ.get('SECRET_KEY')
    if env_key:
        return env_key
    path = os.path.join(DATA_DIR, '.secret_key')
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            key = fh.read().strip()
    except OSError:
        key = ''
    if not key:
        key = secrets.token_hex(32)
        try:
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(key)
        except OSError:
            pass
    return key


app.secret_key = load_secret_key()
# 登录状态默认长期有效：永久会话 Cookie，随访问自动续期。
app.config.update(
    PERMANENT_SESSION_LIFETIME=timedelta(days=3650),
    SESSION_PERMANENT=True,
    SESSION_REFRESH_EACH_REQUEST=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
)

# 服务端锁令牌：点击「锁定网站」时轮换，旧的会话 Cookie 立即失效。
AUTH_TOKEN_PATH = os.path.join(DATA_DIR, '.auth_token')


def password_fingerprint():
    return hmac.new(str(app.secret_key).encode(), str(ACCESS_PASSWORD).encode(),
                    'sha256').hexdigest()[:16]


def load_auth_token():
    try:
        with open(AUTH_TOKEN_PATH, 'r', encoding='utf-8') as fh:
            raw = fh.read().strip()
    except OSError:
        raw = ''
    prefix, _, token = raw.partition(':')
    # 密码变更后自动作废旧令牌，避免旧会话继续有效
    if prefix != password_fingerprint():
        token = ''
    if not token:
        token = secrets.token_hex(16)
        try:
            with open(AUTH_TOKEN_PATH, 'w', encoding='utf-8') as fh:
                fh.write(f'{password_fingerprint()}:{token}')
        except OSError:
            pass
    return token


AUTH_TOKEN = load_auth_token()


def rotate_auth_token():
    global AUTH_TOKEN
    AUTH_TOKEN = secrets.token_hex(16)
    try:
        with open(AUTH_TOKEN_PATH, 'w', encoding='utf-8') as fh:
            fh.write(f'{password_fingerprint()}:{AUTH_TOKEN}')
    except OSError:
        pass
    return AUTH_TOKEN


def is_unlocked():
    return bool(session.get('auth_token')) and session.get('auth_token') == AUTH_TOKEN

# 首次创建分类表时写入的默认分类；之后分类完全由用户在「分类管理」里维护，
# 即使用户把分类删空，也不会再次自动补种。
DEFAULT_CATEGORIES = ['餐饮', '交通', '购物', '居家', '娱乐', '医疗', '教育', '人情',
                      '工资', '奖金', '兼职', '投资收入', '退款', '其他']
MOODS = [
    {'key': 'happy', 'emoji': '😄', 'label': '开心'},
    {'key': 'calm', 'emoji': '😌', 'label': '平静'},
    {'key': 'excited', 'emoji': '🤩', 'label': '兴奋'},
    {'key': 'tired', 'emoji': '😮‍💨', 'label': '疲惫'},
    {'key': 'anxious', 'emoji': '😰', 'label': '焦虑'},
    {'key': 'sad', 'emoji': '😢', 'label': '难过'},
    {'key': 'angry', 'emoji': '😤', 'label': '生气'},
]
MOOD_MAP = {m['key']: m for m in MOODS}
CHANNELS = ('bank','wechat','alipay')
CHANNEL_LABELS = {'bank':'银行卡','wechat':'微信','alipay':'支付宝'}
COVER_EXTS = {'png','jpg','jpeg','webp','gif'}
COVER_MAX_BYTES = 5 * 1024 * 1024


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=5000')
    existing_tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    categories_is_new = 'categories' not in existing_tables
    conn.execute('''CREATE TABLE IF NOT EXISTS categories (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
        sort_order INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    if categories_is_new:
        # 只在首次建表时写入默认分类，保证用户删空分类后不会被自动补回
        for idx, name in enumerate(DEFAULT_CATEGORIES, 1):
            conn.execute('INSERT OR IGNORE INTO categories(name, sort_order) VALUES(?,?)', (name, idx))
    conn.execute('''CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK(kind IN ('income','expense')),
        amount REAL NOT NULL CHECK(amount > 0), category TEXT NOT NULL,
        account TEXT NOT NULL DEFAULT '银行卡', tx_date TEXT NOT NULL, note TEXT DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    conn.execute('''CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, bank TEXT NOT NULL, card_name TEXT NOT NULL,
        card_type TEXT NOT NULL DEFAULT 'debit', debit_class TEXT DEFAULT 'I类卡',
        purpose TEXT DEFAULT '', balance REAL NOT NULL DEFAULT 0,
        balance_mode TEXT NOT NULL DEFAULT 'auto', credit_limit REAL NOT NULL DEFAULT 0,
        credit_used REAL NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        card_number TEXT DEFAULT '', channel TEXT NOT NULL DEFAULT 'bank',
        channel_account TEXT DEFAULT '', monthly_limit REAL NOT NULL DEFAULT 0,
        cover_image TEXT DEFAULT '', category_id INTEGER)''')
    # 机构分组的自定义顺序：name 存分组键（银行名，或「微信」「支付宝」）
    conn.execute('''CREATE TABLE IF NOT EXISTS group_order (
        name TEXT PRIMARY KEY, sort_order INTEGER NOT NULL DEFAULT 0)''')
    # 应用级配置（模型 provider / 地址 / 模型名 / 密钥），随数据库一起备份
    conn.execute('''CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')''')
    conn.execute('''CREATE TABLE IF NOT EXISTS transfers (
        id INTEGER PRIMARY KEY AUTOINCREMENT, from_account_id INTEGER, to_account_id INTEGER,
        amount REAL NOT NULL, transfer_type TEXT NOT NULL DEFAULT 'transfer',
        tx_date TEXT NOT NULL, note TEXT DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    # 冷静室：想买但先冷却的东西
    conn.execute('''CREATE TABLE IF NOT EXISTS cooling_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        amount REAL NOT NULL CHECK(amount > 0), category TEXT NOT NULL,
        account_id INTEGER, note TEXT DEFAULT '', cooling_days INTEGER NOT NULL DEFAULT 3,
        created_date TEXT NOT NULL, unlock_date TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'cooling' CHECK(status IN ('cooling','bought','skipped')),
        decided_date TEXT DEFAULT '', transaction_id INTEGER,
        saved_amount REAL NOT NULL DEFAULT 0)''')
    conn.execute('''CREATE TABLE IF NOT EXISTS time_capsules (
        id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, message TEXT NOT NULL,
        target_date TEXT NOT NULL, target_amount REAL NOT NULL DEFAULT 0,
        created_date TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        opened_at TEXT DEFAULT '')''')
    conn.execute('''CREATE TABLE IF NOT EXISTS spending_challenges (
        id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
        category TEXT NOT NULL DEFAULT '', start_date TEXT NOT NULL, end_date TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, active INTEGER NOT NULL DEFAULT 1)''')
    # Add new columns safely to legacy tables
    tx_columns = {r['name'] for r in conn.execute('PRAGMA table_info(transactions)').fetchall()}
    for name, decl in [
        ('account_id', 'INTEGER'), ('effect_applied', 'INTEGER NOT NULL DEFAULT 0'),
        ('mood', "TEXT DEFAULT ''"), ('impulse', 'INTEGER NOT NULL DEFAULT 0'),
        # 微信 / 支付宝流水导入后对应的规范化列
        ('tx_time', "TEXT DEFAULT ''"), ('counterparty', "TEXT DEFAULT ''"),
        ('goods', "TEXT DEFAULT ''"), ('payment_method', "TEXT DEFAULT ''"),
        ('status', "TEXT DEFAULT ''"), ('trade_no', "TEXT DEFAULT ''"),
        ('merchant_no', "TEXT DEFAULT ''"), ('source', "TEXT DEFAULT ''"),
    ]:
        if name not in tx_columns:
            try:
                conn.execute(f'ALTER TABLE transactions ADD COLUMN {name} {decl}')
            except sqlite3.OperationalError as exc:
                # 并发请求可能同时执行迁移，忽略另一请求已添加该列
                if 'duplicate column' not in str(exc).lower():
                    raise
    conn.execute('CREATE INDEX IF NOT EXISTS idx_transactions_trade_no ON transactions(trade_no)')
    account_columns = {r['name'] for r in conn.execute('PRAGMA table_info(accounts)').fetchall()}
    for name, decl in [
        ('card_number', "TEXT DEFAULT ''"),
        ('channel', "TEXT NOT NULL DEFAULT 'bank'"),
        ('channel_account', "TEXT DEFAULT ''"),
        ('monthly_limit', 'REAL NOT NULL DEFAULT 0'),
        ('cover_image', "TEXT DEFAULT ''"),
    ]:
        if name not in account_columns:
            try:
                conn.execute(f'ALTER TABLE accounts ADD COLUMN {name} {decl}')
            except sqlite3.OperationalError as exc:
                if 'duplicate column' not in str(exc).lower():
                    raise
    if 'sort_order' not in account_columns:
        try:
            conn.execute('ALTER TABLE accounts ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0')
            # 首次迁移：沿用原来「新账户在前」的顺序，用户不会看到顺序突变
            ids = [r['id'] for r in conn.execute('SELECT id FROM accounts ORDER BY id DESC').fetchall()]
            for idx, aid in enumerate(ids, 1):
                conn.execute('UPDATE accounts SET sort_order=? WHERE id=?', (idx, aid))
        except sqlite3.OperationalError as exc:
            if 'duplicate column' not in str(exc).lower():
                raise
    if 'category_id' not in account_columns:
        try:
            conn.execute('ALTER TABLE accounts ADD COLUMN category_id INTEGER')
            # 首次迁移：按账户名称/用途给旧账户补一个默认分类，之后可在银行卡页随时改
            backfill_account_categories(conn)
        except sqlite3.OperationalError as exc:
            if 'duplicate column' not in str(exc).lower():
                raise
    # 已移除本地 Ollama 支持：清掉遗留的本地模型配置，避免继续指向 11434
    legacy = conn.execute(
        "SELECT key FROM app_settings WHERE key='ai.provider' "
        "OR (key='ai.base_url' AND value LIKE '%:11434%')").fetchall()
    if legacy:
        keys = {r['key'] for r in legacy}
        if 'ai.base_url' in keys:  # 旧的本地配置整组清空，让用户重新填云端接口
            conn.execute("DELETE FROM app_settings WHERE key IN ('ai.base_url','ai.model','ai.api_key')")
        conn.execute("DELETE FROM app_settings WHERE key='ai.provider'")
    conn.commit()
    return conn


# ---------- 分类（用户可在「分类管理」自行增删改） ----------

ACCOUNT_CATEGORY_KEYWORDS = [
    ('医疗', ('看病', '医院', '医疗', '体检', '药')),
    ('交通', ('交通', '出行', '地铁', '公交', '打车', '滴滴', '加油', '停车')),
    ('居家', ('水电', '房租', '物业', '居家', '日用', '日常品', '超市', '家具')),
    ('餐饮', ('饭', '餐', '应酬', '吃喝', '奶茶', '咖啡')),
    ('购物', ('购物', '形象', '服饰', '衣服', '鞋', '美妆')),
    ('教育', ('教育', '学习', '书', '课程', '培训')),
    ('人情', ('人情', '红包', '礼物', '礼金')),
    ('娱乐', ('娱乐', '旅游', 'dating', '周末', '订阅', '会员', '游戏', '电影', 'app')),
]


def category_rows(conn):
    return [dict(r) for r in conn.execute(
        'SELECT id,name,sort_order FROM categories ORDER BY sort_order, id').fetchall()]


def category_names(conn):
    return [r['name'] for r in conn.execute(
        'SELECT name FROM categories ORDER BY sort_order, id').fetchall()]


def category_exists(conn, name):
    return bool(conn.execute('SELECT 1 FROM categories WHERE name=?', (name,)).fetchone())


def category_payload(conn):
    items = category_rows(conn)
    tx_counts = {r['category']: r['c'] for r in conn.execute(
        'SELECT category, COUNT(*) c FROM transactions GROUP BY category').fetchall()}
    account_counts = {r['category_id']: r['c'] for r in conn.execute(
        'SELECT category_id, COUNT(*) c FROM accounts WHERE category_id IS NOT NULL GROUP BY category_id').fetchall()}
    for item in items:
        item['tx_count'] = int(tx_counts.get(item['name'], 0))
        item['account_count'] = int(account_counts.get(item['id'], 0))
    return items


def infer_account_category(text):
    """首次迁移旧账户时，按名称/用途猜一个合理分类；猜不到归入「其他」。"""
    low = str(text or '').lower()
    for cat, kws in ACCOUNT_CATEGORY_KEYWORDS:
        for kw in kws:
            if kw.lower() in low:
                return cat
    return '其他'


def backfill_account_categories(conn):
    cats = {r['name']: r['id'] for r in conn.execute('SELECT id,name FROM categories').fetchall()}
    if not cats:
        return
    fallback = cats.get('其他') or next(iter(cats.values()))
    for a in conn.execute('SELECT id,bank,card_name,purpose FROM accounts').fetchall():
        text = f"{a['card_name'] or ''} {a['purpose'] or ''} {a['bank'] or ''}"
        cid = cats.get(infer_account_category(text)) or fallback
        conn.execute('UPDATE accounts SET category_id=? WHERE id=?', (cid, a['id']))


def parse_money(value, label, default=0.0, allow_negative=False):
    if value is None or value == '':
        return default
    try:
        number = round(float(value), 2)
    except (TypeError, ValueError):
        raise ValueError(f'{label}必须是数字')
    if not allow_negative and number < 0:
        raise ValueError(f'{label}不能为负数')
    return number


def parse_active(value, default=1):
    if value is None or value == '':
        return int(default)
    if isinstance(value, bool):
        return 1 if value else 0
    text = str(value).strip().lower()
    if text in ('1', 'true', 'on', 'yes'):
        return 1
    if text in ('0', 'false', 'off', 'no'):
        return 0
    raise ValueError('启用状态不正确')


def normalize_month(value):
    text = str(value or '').strip()
    if not text:
        return date.today().strftime('%Y-%m')
    try:
        parsed = datetime.strptime(text + '-01', '%Y-%m-%d')
    except ValueError:
        raise ValueError('月份格式应为 YYYY-MM')
    # 统一补零，避免 2026-1 这类输入生成匹配不到库内 YYYY-MM 的查询前缀
    return parsed.strftime('%Y-%m')


def normalize_day(value):
    text = str(value or '').strip()
    if not text:
        return date.today().isoformat()
    try:
        parsed = datetime.strptime(text, '%Y-%m-%d')
    except ValueError:
        raise ValueError('日期格式应为 YYYY-MM-DD')
    return parsed.strftime('%Y-%m-%d')


def prev_month(month):
    year, mon = int(month[:4]), int(month[5:7])
    if mon == 1:
        return f'{year - 1}-12'
    return f'{year}-{mon - 1:02d}'


def prev_day(day):
    parsed = datetime.strptime(day, '%Y-%m-%d').date() - timedelta(days=1)
    return parsed.isoformat()


def period_from_month(month):
    month = normalize_month(month)
    return dict(period='month', day='', month=month, key=month, label=month,
                previous_key=prev_month(month), previous_label=prev_month(month))


def period_from_day(day):
    day = normalize_day(day)
    return dict(period='day', day=day, month=day[:7], key=day, label=day,
                previous_key=prev_day(day), previous_label=prev_day(day))


def normalize_period(args):
    """把请求参数归一成按日或按月的统计口径。

    兼容旧调用：?month=YYYY-MM 仍是按月；?day=YYYY-MM-DD 自动按日；
    显式 ?period=day|month 优先。
    """
    raw = str(args.get('period') or '').strip().lower()
    day_arg = args.get('day') or args.get('date')
    month_arg = args.get('month')
    if raw == 'day' or (raw not in ('month', 'day') and day_arg and not month_arg):
        return period_from_day(day_arg)
    return period_from_month(month_arg)


def all_accounts(conn, active_only=False):
    sql = ('SELECT a.*, c.name AS category_name FROM accounts a '
           'LEFT JOIN categories c ON c.id=a.category_id'
           + (' WHERE a.active=1' if active_only else '')
           + ' ORDER BY a.sort_order, a.id DESC')
    rows = []
    for r in conn.execute(sql).fetchall():
        item = dict(r)
        item['category_name'] = item.get('category_name') or ''
        rows.append(item)
    return rows


def usage_by_account(conn, prefix):
    rows = conn.execute(
        "SELECT account_id, SUM(amount) used FROM transactions "
        "WHERE kind='expense' AND account_id IS NOT NULL AND tx_date LIKE ? GROUP BY account_id",
        (prefix + '%',)).fetchall()
    return {r['account_id']: round(float(r['used'] or 0), 2) for r in rows}


def month_usage(conn, month):
    return usage_by_account(conn, month)


def decorate_accounts(accounts, usage, month):
    result = []
    for a in accounts:
        item = dict(a)
        limit = round(float(item.get('monthly_limit') or 0), 2)
        used = round(float(usage.get(item['id'], 0)), 2)
        item['channel'] = item.get('channel') or 'bank'
        item['channel_label'] = CHANNEL_LABELS.get(item['channel'], '银行卡')
        item['month'] = month
        item['month_used'] = used
        item['monthly_limit'] = limit
        item['month_remaining'] = round(max(0, limit - used), 2) if limit > 0 else None
        item['month_percent'] = round(used / limit * 100, 1) if limit > 0 else None
        item['month_over'] = bool(limit > 0 and used > limit)
        item['cover_url'] = f"/static/uploads/covers/{item['cover_image']}" if item.get('cover_image') else ''
        result.append(item)
    return result


def account_effect(conn, account_id, kind, amount, apply=True):
    if not account_id:
        return
    a = conn.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    if not a or a['balance_mode'] != 'auto':
        return
    if a['card_type'] == 'credit':
        delta = amount if kind == 'expense' else -amount
        conn.execute('UPDATE accounts SET credit_used=MAX(0,credit_used+?) WHERE id=?', (delta, account_id))
    else:
        delta = -amount if kind == 'expense' else amount
        conn.execute('UPDATE accounts SET balance=balance+? WHERE id=?', (delta, account_id))


TX_DETAIL_FIELDS = ('tx_time', 'counterparty', 'goods', 'payment_method',
                    'status', 'trade_no', 'merchant_no', 'source')


def normalize_tx_time(value):
    text = str(value or '').strip()
    if not text:
        return ''
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M',
                '%Y-%m-%dT%H:%M', '%Y-%m-%d'):
        try:
            return datetime.strptime(text, fmt).strftime('%Y-%m-%d %H:%M:%S')
        except ValueError:
            continue
    raise ValueError('交易时间格式不正确')


def validate_transaction(conn, data, existing=None):
    ex = dict(existing) if existing is not None else {}

    def opt(key, default=''):
        if key in data:
            return data.get(key)
        return ex.get(key, default) if existing is not None else default

    kind = str(data.get('kind', '')).lower()
    if kind not in ('income', 'expense'):
        raise ValueError('收支类型不正确')
    try:
        amount = round(float(data.get('amount', 0)), 2)
    except Exception:
        raise ValueError('金额必须是数字')
    if amount <= 0:
        raise ValueError('金额必须大于0')

    category = str(data.get('category', '') or '').strip()
    if not category:
        raise ValueError('请选择分类')
    if not category_exists(conn, category):
        raise ValueError('选择的分类不存在，请先在分类管理中添加')

    tx_date = str(opt('tx_date', '') or date.today().isoformat())
    try:
        tx_date = datetime.strptime(tx_date, '%Y-%m-%d').strftime('%Y-%m-%d')
    except Exception:
        raise ValueError('日期格式应为 YYYY-MM-DD')
    tx_time = normalize_tx_time(opt('tx_time', ''))
    if tx_time and not data.get('tx_date'):
        tx_date = tx_time[:10]

    note = str(opt('note', '') or '').strip()[:500]
    account_id = (data.get('account_id') if 'account_id' in data else ex.get('account_id')) or None
    if account_id:
        try:
            account_id = int(account_id)
        except (TypeError, ValueError):
            raise ValueError('选择的账户不正确')
        if not conn.execute('SELECT 1 FROM accounts WHERE id=?', (account_id,)).fetchone():
            raise ValueError('选择的账户不存在')
    else:
        account_id = None

    mood = str(opt('mood', '') or '').strip()
    if mood and mood not in MOOD_MAP:
        raise ValueError('心情选项不正确')
    impulse = parse_active(opt('impulse', 0), 0)

    source = str(opt('source', '') or '').strip().lower()
    if source in ('manual',):
        source = ''
    if source not in ('', 'wechat', 'alipay'):
        raise ValueError('账单来源不正确')
    details = {
        'tx_time': tx_time,
        'counterparty': str(opt('counterparty', '') or '').strip()[:120],
        'goods': str(opt('goods', '') or '').strip()[:300],
        'payment_method': str(opt('payment_method', '') or '').strip()[:120],
        'status': str(opt('status', '') or '').strip()[:60],
        'trade_no': str(opt('trade_no', '') or '').strip()[:80],
        'merchant_no': str(opt('merchant_no', '') or '').strip()[:80],
        'source': source,
    }
    return dict(kind=kind, amount=amount, category=category, tx_date=tx_date, note=note,
                account_id=account_id, mood=mood, impulse=impulse, **details)


def created_at_local(value):
    """把 created_at 换成本地时间文本（精确到秒）。

    created_at 由 SQLite 的 CURRENT_TIMESTAMP 写入，存的是 UTC 且不带时区标记。
    这里按 APP_TZ 换成目标时区，不依赖进程默认时区——服务器/容器默认可能是 UTC，
    直接 astimezone() 会等于没转换，显示出来就慢 8 小时。
    """
    if not value:
        return ''
    text = str(value).strip()
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M:%S.%f'):
        try:
            utc = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            local = utc.astimezone(LOCAL_TZ) if LOCAL_TZ else utc.astimezone()
            return local.strftime('%Y-%m-%d %H:%M:%S')
        except ValueError:
            continue
    return text


def with_created_at(rows):
    """给账单行补上本地时间的创建时间，原始 UTC 值保留以便核对。"""
    for row in rows:
        row['created_at_local'] = created_at_local(row.get('created_at'))
    return rows


def insert_transaction(conn, kind, amount, category, tx_date, note='', account_id=None,
                       mood='', impulse=0, details=None):
    """写入一条账单并立即应用账户余额/信用卡联动。调用方负责 commit/rollback。"""
    account_name = '未指定账户'
    if account_id:
        a = conn.execute('SELECT bank,card_name FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not a:
            raise ValueError('选择的账户不存在')
        account_name = f"{a['bank']} · {a['card_name']}"
    cols = ['kind', 'amount', 'category', 'account', 'tx_date', 'note',
            'account_id', 'effect_applied', 'mood', 'impulse']
    vals = [kind, amount, category, account_name, tx_date, note, account_id, 0, mood, impulse]
    for key in TX_DETAIL_FIELDS:
        cols.append(key)
        vals.append(str((details or {}).get(key) or '')[:300])
    placeholders = ','.join('?' * len(cols))
    cur = conn.execute(
        f"INSERT INTO transactions({','.join(cols)}) VALUES({placeholders})", vals)
    tid = cur.lastrowid
    tx = conn.execute('SELECT * FROM transactions WHERE id=?', (tid,)).fetchone()
    tx_effect_apply(conn, tx)
    return tid


def tx_effect_reverse(conn, tx):
    # Reverse exactly the recorded effect, even if the card's mode was changed later.
    if tx['effect_applied'] and tx['account_id']:
        a = conn.execute('SELECT card_type FROM accounts WHERE id=?', (tx['account_id'],)).fetchone()
        if a:
            if a['card_type'] == 'credit':
                delta = -tx['amount'] if tx['kind'] == 'expense' else tx['amount']
                conn.execute('UPDATE accounts SET credit_used=MAX(0,credit_used+?) WHERE id=?', (delta, tx['account_id']))
            else:
                delta = tx['amount'] if tx['kind'] == 'expense' else -tx['amount']
                conn.execute('UPDATE accounts SET balance=balance+? WHERE id=?', (delta, tx['account_id']))


def tx_effect_apply(conn, tx):
    if tx['account_id']:
        a = conn.execute('SELECT balance_mode FROM accounts WHERE id=?', (tx['account_id'],)).fetchone()
        if a and a['balance_mode'] == 'auto':
            account_effect(conn, tx['account_id'], tx['kind'], tx['amount'], apply=True)
            conn.execute('UPDATE transactions SET effect_applied=1 WHERE id=?', (tx['id'],))
        else:
            conn.execute('UPDATE transactions SET effect_applied=0 WHERE id=?', (tx['id'],))


def parse_account_payload(data, existing=None, conn=None):
    """Validate and normalize the account payload shared by create and update."""
    ex = existing or {}

    def pick(key, default):
        return data[key] if key in data and data[key] is not None else default

    bank = str(pick('bank', ex.get('bank', ''))).strip()
    card_name = str(pick('card_name', ex.get('card_name', ''))).strip()
    if not bank or not card_name:
        raise ValueError('银行名称和账户名称不能为空')

    channel = str(pick('channel', ex.get('channel', 'bank'))).strip().lower()
    if channel not in CHANNELS:
        raise ValueError('账户渠道不正确')

    card_type = str(pick('card_type', ex.get('card_type', 'debit')))
    if card_type not in ('debit','credit'):
        raise ValueError('账户类型不正确')
    if channel != 'bank':
        card_type = 'debit'

    mode = str(pick('balance_mode', ex.get('balance_mode', 'auto')))
    if mode not in ('auto','manual'):
        raise ValueError('余额管理方式不正确')

    debit_class = str(pick('debit_class', ex.get('debit_class', 'I类卡')) or '')
    if channel != 'bank' or card_type == 'credit':
        debit_class = ''

    card_number = ''.join(ch for ch in str(pick('card_number', ex.get('card_number', '')) or '') if ch.isdigit())
    if channel != 'bank':
        card_number = ''
    if len(card_number) > 19:
        raise ValueError('银行卡号最多19位数字')

    channel_account = str(pick('channel_account', ex.get('channel_account', '')) or '').strip()[:64]
    if channel == 'bank':
        channel_account = ''

    balance = parse_money(pick('balance', ex.get('balance', 0)), '余额')
    credit_limit = parse_money(pick('credit_limit', ex.get('credit_limit', 0)), '信用额度')
    credit_used = parse_money(pick('credit_used', ex.get('credit_used', 0)), '已用额度')
    if card_type != 'credit':
        credit_limit = 0
        credit_used = 0
    monthly_limit = parse_money(pick('monthly_limit', ex.get('monthly_limit', 0)), '每月最高使用额度')
    active = parse_active(pick('active', ex.get('active', 1)), 1)
    purpose = str(pick('purpose', ex.get('purpose', '')) or '').strip()[:200]

    # 账户必须关联一个分类：新建时必填；更新时未传 category_id 则保留原值
    if 'category_id' in data:
        raw_category = data.get('category_id')
        if raw_category in (None, ''):
            raise ValueError('请选择关联分类')
        try:
            category_id = int(raw_category)
        except (TypeError, ValueError):
            raise ValueError('选择的分类不正确')
    elif existing is not None:
        category_id = ex.get('category_id')
    else:
        raise ValueError('请选择关联分类')
    if category_id is not None:
        if conn is None or not conn.execute('SELECT 1 FROM categories WHERE id=?', (category_id,)).fetchone():
            raise ValueError('选择的分类不存在，请先在分类管理中添加')

    return dict(bank=bank, card_name=card_name, card_type=card_type, debit_class=debit_class,
                purpose=purpose, balance=balance, balance_mode=mode, credit_limit=credit_limit,
                credit_used=credit_used, active=active, card_number=card_number, channel=channel,
                channel_account=channel_account, monthly_limit=monthly_limit,
                category_id=category_id)


def remove_cover_file(filename):
    if not filename:
        return
    path = os.path.join(COVER_DIR, os.path.basename(filename))
    if os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass


def period_totals(conn, prefix):
    row = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN kind='income' THEN amount END),0) income,"
        "COALESCE(SUM(CASE WHEN kind='expense' THEN amount END),0) expense,"
        "COUNT(*) count FROM transactions WHERE tx_date LIKE ?", (prefix + '%',)).fetchone()
    item = dict(row)
    item['income'] = round(float(item['income']), 2)
    item['expense'] = round(float(item['expense']), 2)
    item['balance'] = round(item['income'] - item['expense'], 2)
    return item


def stats_payload(conn, p):
    """按 period_from_month / period_from_day 的口径聚合统计数据。"""
    current = period_totals(conn, p['key'])
    previous = period_totals(conn, p['previous_key'])
    cats = [dict(r) for r in conn.execute(
        "SELECT kind,category,ROUND(SUM(amount),2) amount FROM transactions "
        "WHERE tx_date LIKE ? GROUP BY kind,category ORDER BY amount DESC", (p['key'] + '%',)).fetchall()]
    daily = [dict(r) for r in conn.execute(
        "SELECT tx_date,SUM(CASE WHEN kind='income' THEN amount ELSE 0 END) income,"
        "SUM(CASE WHEN kind='expense' THEN amount ELSE 0 END) expense FROM transactions "
        "WHERE tx_date LIKE ? GROUP BY tx_date ORDER BY tx_date", (p['key'] + '%',)).fetchall()]
    accounts = decorate_accounts(all_accounts(conn), usage_by_account(conn, p['month']), p['month'])
    day_usage = usage_by_account(conn, p['day']) if p['period'] == 'day' else {}
    assets = round(sum(float(a['balance']) for a in accounts if a['card_type'] == 'debit'), 2)
    liabilities = round(sum(float(a['credit_used']) for a in accounts if a['card_type'] == 'credit'), 2)
    result = dict(current)
    result.update(
        period=p['period'], label=p['label'], key=p['key'], day=p['day'], month=p['month'],
        current=current, previous=previous, previous_label=p['previous_label'],
        categories=cats, daily=daily, accounts=accounts,
        assets=assets, liabilities=liabilities, net_assets=round(assets - liabilities, 2),
        account_day_usage={str(k): v for k, v in day_usage.items()},
        limit_cards=[{'id': a['id'], 'name': f"{a['bank']} · {a['card_name']}", 'limit': a['monthly_limit'],
                      'used': a['month_used'], 'remaining': a['month_remaining'],
                      'percent': a['month_percent'], 'over': a['month_over'],
                      'day_used': day_usage.get(a['id'], 0) if p['period'] == 'day' else None}
                     for a in accounts if a['monthly_limit'] > 0],
    )
    return result


def cooling_payload(conn, today=None):
    today = today or date.today()
    rows = conn.execute(
        'SELECT c.*, a.bank, a.card_name FROM cooling_items c '
        'LEFT JOIN accounts a ON a.id=c.account_id '
        "ORDER BY CASE c.status WHEN 'cooling' THEN 0 ELSE 1 END, c.unlock_date, c.id DESC").fetchall()
    items = []
    for row in rows:
        item = dict(row)
        unlock = datetime.strptime(item['unlock_date'], '%Y-%m-%d').date()
        item['days_left'] = max(0, (unlock - today).days)
        item['ready'] = item['status'] == 'cooling' and today >= unlock
        items.append(item)

    active = [i for i in items if i['status'] == 'cooling']
    month_prefix = today.strftime('%Y-%m')
    saved_month = sum(i['amount'] for i in items
                      if i['status'] == 'skipped' and str(i['decided_date']).startswith(month_prefix))
    saved_total = sum(i['amount'] for i in items if i['status'] == 'skipped')
    streak = 0
    for item in sorted([i for i in items if i['status'] in ('bought', 'skipped')],
                       key=lambda i: (i['decided_date'], i['id']), reverse=True):
        if item['status'] != 'skipped':
            break
        streak += 1

    milestones = [1000, 5000, 10000, 50000, 100000]
    next_milestone = next((m for m in milestones if m > saved_total), None)
    if next_milestone is None and saved_total > 0:
        next_milestone = ((int(saved_total) // 100000) + 1) * 100000
    summary = {
        'cooling_count': len(active),
        'ready_count': len([i for i in active if i['ready']]),
        'locked_amount': round(sum(i['amount'] for i in active), 2),
        'saved_month': round(saved_month, 2),
        'saved_total': round(saved_total, 2),
        'streak': streak,
        'next_milestone': next_milestone,
        'milestone_percent': (round(saved_total / next_milestone * 100, 1)
                              if next_milestone else (100.0 if saved_total > 0 else 0.0)),
    }
    return {'items': items, 'summary': summary}


def mood_payload(conn, month):
    month = normalize_month(month)
    prefix = month + '%'
    rows = [dict(r) for r in conn.execute(
        'SELECT tx_date, kind, amount, category, mood, impulse FROM transactions '
        'WHERE tx_date LIKE ? ORDER BY tx_date, id', (prefix,)).fetchall()]
    expenses = [r for r in rows if r['kind'] == 'expense']
    total_expense = round(sum(float(r['amount']) for r in expenses), 2)

    stats = {m['key']: {'key': m['key'], 'emoji': m['emoji'], 'label': m['label'],
                        'count': 0, 'amount': 0.0} for m in MOODS}
    calendar = {}
    for r in rows:
        day = r['tx_date']
        cell = calendar.setdefault(day, {'date': day, 'expense': 0.0, 'count': 0, 'moods': {}})
        cell['count'] += 1
        if r['kind'] == 'expense':
            cell['expense'] = round(cell['expense'] + float(r['amount']), 2)
        if r['mood'] in stats:
            cell['moods'][r['mood']] = cell['moods'].get(r['mood'], 0) + 1
            if r['kind'] == 'expense':
                stats[r['mood']]['count'] += 1
                stats[r['mood']]['amount'] = round(stats[r['mood']]['amount'] + float(r['amount']), 2)

    moods = []
    for item in stats.values():
        item['avg'] = round(item['amount'] / item['count'], 2) if item['count'] else 0
        moods.append(item)
    moods.sort(key=lambda m: (m['amount'], m['count']), reverse=True)

    calendar_rows = []
    for cell in sorted(calendar.values(), key=lambda c: c['date']):
        dominant = ''
        if cell['moods']:
            dominant = max(cell['moods'].items(), key=lambda kv: kv[1])[0]
        mood = MOOD_MAP.get(dominant)
        calendar_rows.append({
            'date': cell['date'], 'expense': cell['expense'], 'count': cell['count'],
            'mood': dominant, 'emoji': mood['emoji'] if mood else '',
            'label': mood['label'] if mood else '',
        })

    mood_count = sum(m['count'] for m in moods)
    impulse_rows = [r for r in expenses if r['impulse']]
    impulse_amount = round(sum(float(r['amount']) for r in impulse_rows), 2)
    top_impulse_category = ''
    if impulse_rows:
        by_cat = {}
        for r in impulse_rows:
            by_cat[r['category']] = by_cat.get(r['category'], 0) + float(r['amount'])
        top_impulse_category = max(by_cat.items(), key=lambda kv: kv[1])[0]

    top_mood = moods[0] if moods and moods[0]['count'] else None
    insight = {'text': ''}
    usable = [m for m in moods if m['count'] >= 2]
    if len(usable) >= 2:
        high = max(usable, key=lambda m: m['avg'])
        low = min(usable, key=lambda m: m['avg'])
        if high['avg'] > 0 and low['avg'] > 0:
            diff = (high['avg'] - low['avg']) / low['avg'] * 100
            if diff >= 5:
                insight = {
                    'text': f"{high['label']}时平均每笔 ¥{high['avg']:.2f}，比{low['label']}时高 {diff:.0f}%",
                    'mood': high['key'],
                }
            elif diff <= -5:
                insight = {
                    'text': f"{low['label']}时平均每笔 ¥{low['avg']:.2f}，比{high['label']}时低 {abs(diff):.0f}%",
                    'mood': low['key'],
                }
    elif mood_count >= 2:
        insight = {'text': '心情样本还不多，再记几笔，这里就能看出不同心情下的花钱差异。'}
    return {
        'month': month,
        'total_count': len(rows),
        'expense_count': len(expenses),
        'mood_count': mood_count,
        'mood_ratio': round(mood_count / len(expenses) * 100, 1) if expenses else 0,
        'total_expense': total_expense,
        'moods': moods,
        'top_mood': top_mood,
        'impulse': {
            'count': len(impulse_rows),
            'amount': impulse_amount,
            'percent': round(impulse_amount / total_expense * 100, 1) if total_expense else 0,
            'top_category': top_impulse_category,
        },
        'calendar': calendar_rows,
        'insight': insight,
    }


def parallel_payload(conn):
    months = [r['month'] for r in conn.execute(
        "SELECT substr(tx_date,1,7) month, COUNT(*) c FROM transactions "
        "GROUP BY month ORDER BY month DESC LIMIT 12").fetchall()]
    if not months:
        return {'months': [], 'months_used': 0, 'categories': [], 'total_avg': 0,
                'income_avg': 0, 'range_label': ''}
    months = sorted(months)
    placeholders = ','.join('?' for _ in months)
    params = list(months)
    expense_rows = conn.execute(
        f"SELECT category, SUM(amount) amount FROM transactions "
        f"WHERE kind='expense' AND substr(tx_date,1,7) IN ({placeholders}) "
        f"GROUP BY category ORDER BY amount DESC", params).fetchall()
    total_expense = conn.execute(
        f"SELECT COALESCE(SUM(amount),0) FROM transactions "
        f"WHERE kind='expense' AND substr(tx_date,1,7) IN ({placeholders})", params).fetchone()[0]
    total_income = conn.execute(
        f"SELECT COALESCE(SUM(amount),0) FROM transactions "
        f"WHERE kind='income' AND substr(tx_date,1,7) IN ({placeholders})", params).fetchone()[0]
    used = len(months)
    categories = [{'category': r['category'], 'avg': round(float(r['amount']) / used, 2)}
                  for r in expense_rows]
    return {
        'months': months,
        'months_used': used,
        'categories': categories,
        'total_avg': round(float(total_expense) / used, 2),
        'income_avg': round(float(total_income) / used, 2),
        'range_label': f'{months[0]} ~ {months[-1]}',
    }


def parse_cooling_payload(conn, data):
    name = str(data.get('name', '')).strip()[:80]
    if not name:
        raise ValueError('想买的东西不能为空')
    amount = parse_money(data.get('amount'), '金额')
    if amount <= 0:
        raise ValueError('金额必须大于0')
    category = str(data.get('category', '') or '').strip()
    if not category:
        names = category_names(conn)
        if not names:
            raise ValueError('还没有分类，请先添加一个分类')
        category = names[0]
    if not category_exists(conn, category):
        raise ValueError('分类不正确')
    try:
        cooling_days = int(data.get('cooling_days', 3))
    except (TypeError, ValueError):
        raise ValueError('冷静天数不正确')
    if cooling_days < 1 or cooling_days > 30:
        raise ValueError('冷静天数应在 1-30 天之间')
    account_id = data.get('account_id') or None
    if account_id:
        try:
            account_id = int(account_id)
        except (TypeError, ValueError):
            raise ValueError('选择的账户不正确')
        if not conn.execute('SELECT id FROM accounts WHERE id=?', (account_id,)).fetchone():
            raise ValueError('选择的账户不存在')
    else:
        account_id = None
    note = str(data.get('note', '')).strip()[:500]
    return dict(name=name, amount=amount, category=category, account_id=account_id,
                note=note, cooling_days=cooling_days)


# ---------------- 时间胶囊 ----------------

def capsule_payload(conn, today=None):
    today = today or date.today()
    rows = conn.execute('SELECT * FROM time_capsules ORDER BY target_date, id DESC').fetchall()
    items = []
    for row in rows:
        item = dict(row)
        target = datetime.strptime(item['target_date'], '%Y-%m-%d').date()
        item['days_left'] = max(0, (target - today).days)
        item['ready'] = today >= target
        items.append(item)
    return {'items': items}


def parse_capsule_payload(data):
    title = str(data.get('title', '')).strip()[:80]
    message = str(data.get('message', '')).strip()[:2000]
    if not title:
        raise ValueError('胶囊标题不能为空')
    if not message:
        raise ValueError('写点什么留给未来的自己吧')
    target_date = normalize_day(data.get('target_date'))
    if datetime.strptime(target_date, '%Y-%m-%d').date() <= date.today():
        raise ValueError('目标日期需要晚于今天')
    target_amount = parse_money(data.get('target_amount', 0), '目标金额')
    return dict(title=title, message=message, target_date=target_date, target_amount=target_amount)


def capsule_comparison(conn, item, today=None):
    today = today or date.today()
    accounts = all_accounts(conn)
    assets = round(sum(float(a['balance']) for a in accounts if a['card_type'] == 'debit'), 2)
    liabilities = round(sum(float(a['credit_used']) for a in accounts if a['card_type'] == 'credit'), 2)
    net_assets = round(assets - liabilities, 2)
    spent = conn.execute(
        "SELECT COALESCE(SUM(amount),0) FROM transactions WHERE kind='expense' AND tx_date>=? AND tx_date<=?",
        (item['created_date'], today.isoformat())).fetchone()[0]
    target_amount = round(float(item['target_amount'] or 0), 2)
    return {
        'assets': assets,
        'liabilities': liabilities,
        'net_assets': net_assets,
        'spent_since': round(float(spent), 2),
        'days_elapsed': max(0, (today - datetime.strptime(item['created_date'], '%Y-%m-%d').date()).days),
        'target_amount': target_amount,
        'target_delta': round(net_assets - target_amount, 2) if target_amount > 0 else None,
        'target_reached': bool(target_amount > 0 and net_assets >= target_amount),
    }


# ---------------- 无支出挑战 ----------------

def challenge_payload(conn, today=None):
    today = today or date.today()
    rows = conn.execute('SELECT * FROM spending_challenges ORDER BY active DESC, end_date DESC, id DESC').fetchall()
    items = []
    for row in rows:
        item = dict(row)
        start = datetime.strptime(item['start_date'], '%Y-%m-%d').date()
        end = datetime.strptime(item['end_date'], '%Y-%m-%d').date()
        last = min(today, end)
        elapsed = max(0, (last - start).days + 1) if last >= start else 0
        failed = set()
        if elapsed:
            sql = ("SELECT DISTINCT tx_date FROM transactions WHERE kind='expense' "
                   "AND tx_date>=? AND tx_date<=?")
            params = [item['start_date'], last.isoformat()]
            if item['category']:
                sql += ' AND category=?'
                params.append(item['category'])
            failed = {r['tx_date'] for r in conn.execute(sql, params).fetchall()}
        success = max(0, elapsed - len(failed))
        current = 0
        cursor = last
        while cursor >= start:
            if cursor.isoformat() in failed:
                break
            current += 1
            cursor -= timedelta(days=1)
        best = 0
        run = 0
        cursor = start
        while cursor <= last:
            if cursor.isoformat() in failed:
                run = 0
            else:
                run += 1
                best = max(best, run)
            cursor += timedelta(days=1)
        total_days = max(0, (end - start).days + 1)
        status = 'paused' if not item['active'] else ('upcoming' if today < start else ('finished' if today > end else 'active'))
        milestones = [3, 7, 14, 30]
        next_milestone = next((m for m in milestones if m > current), None)
        item.update({
            'category_label': item['category'] or '任意支出',
            'total_days': total_days,
            'elapsed_days': elapsed,
            'success_days': success,
            'failed_days': len(failed),
            'current_streak': current,
            'best_streak': best,
            'progress': round(elapsed / total_days * 100, 1) if total_days else 0,
            'success_rate': round(success / elapsed * 100, 1) if elapsed else 0,
            'next_milestone': next_milestone,
            'status': status,
        })
        items.append(item)
    return {'items': items, 'today': today.isoformat()}


def parse_challenge_payload(conn, data, existing=None):
    ex = existing or {}
    title = str(data.get('title', ex.get('title', ''))).strip()[:80]
    if not title:
        raise ValueError('挑战名称不能为空')
    category = str(data.get('category', ex.get('category', '')) or '').strip()
    if category and not category_exists(conn, category):
        raise ValueError('分类不正确')
    start_date = normalize_day(data.get('start_date', ex.get('start_date')))
    end_date = normalize_day(data.get('end_date', ex.get('end_date')))
    if start_date > end_date:
        raise ValueError('开始日期不能晚于结束日期')
    active = parse_active(data.get('active', ex.get('active', 1)), 1)
    return dict(title=title, category=category, start_date=start_date, end_date=end_date, active=active)


# ---------------- SBTI 人格 ----------------
#
# 数据来源：SBTI（Silly Behavioral Type Indicator）公开规则
#   · 15 维度 = 5 模型 × 3 维度，每维 L / M / H 三档
#   · 25 个标准人格模板，按 15 位模式串做曼哈顿距离匹配
#   · 相似度 = max(0, round((1 - 距离 / 30) * 100))，最佳 < 60% 兜底 HHHH
#   · DRUNK 依赖原版测评的饮酒门控题，账本无法触发，仅作为图鉴收录
#
# 与原版的差异（必须显式说明，不伪装成原版测评）：
#   原版靠 30 道自评题得到 15 维；账本没有问卷，只能用账单行为做「代理推演」。
#   每个维度都绑定唯一的可观测信号，并把信号原样展示给用户核对。

SBTI_MODELS = [
    {'code': 'S', 'name': '自我模型', 'desc': '你怎么看自己', 'dims': ['S1', 'S2', 'S3']},
    {'code': 'E', 'name': '情感模型', 'desc': '你怎么对待感情', 'dims': ['E1', 'E2', 'E3']},
    {'code': 'A', 'name': '态度模型', 'desc': '你怎么看世界', 'dims': ['A1', 'A2', 'A3']},
    {'code': 'Ac', 'name': '行动驱力模型', 'desc': '你怎么做事', 'dims': ['Ac1', 'Ac2', 'Ac3']},
    {'code': 'So', 'name': '社交模型', 'desc': '你怎么社交', 'dims': ['So1', 'So2', 'So3']},
]

# proxy 是账本里用来推演该维度的唯一信号，UI 会原样展示，便于用户核对
SBTI_DIMS = [
    {'key': 'S1', 'name': '自尊自信', 'low': '严重自我怀疑', 'mid': '自信随境波动', 'high': '内心稳定有数',
     'proxy': '结余率'},
    {'key': 'S2', 'name': '自我清晰度', 'low': '自我认知模糊', 'mid': '偶尔被情绪干扰', 'high': '对自身门儿清',
     'proxy': '备注填写率'},
    {'key': 'S3', 'name': '核心价值', 'low': '偏重舒适安全', 'mid': '上进与躺平拉锯', 'high': '目标/信念驱动',
     'proxy': '长期投入占比'},
    {'key': 'E1', 'name': '依恋安全感', 'low': '高警觉高焦虑', 'mid': '信任与试探交替', 'high': '信任关系、不易受扰',
     'proxy': '负向心情占比'},
    {'key': 'E2', 'name': '情感投入度', 'low': '克制投入、门禁严', 'mid': '投入但留后手', 'high': '全情投入',
     'proxy': '人情支出占比'},
    {'key': 'E3', 'name': '边界与依赖', 'low': '容易黏人', 'mid': '可调节型依赖', 'high': '重视独立空间',
     'proxy': '支出分类跨度'},
    {'key': 'A1', 'name': '世界观倾向', 'low': '防御性怀疑', 'mid': '观望型', 'high': '善意信任',
     'proxy': '信用额度使用率'},
    {'key': 'A2', 'name': '规则与灵活度', 'low': '偏自由灵活', 'mid': '该守则守', 'high': '秩序感强',
     'proxy': '月限额遵守情况'},
    {'key': 'A3', 'name': '人生意义感', 'low': '意义感低', 'mid': '半开机状态', 'high': '有方向感',
     'proxy': '挑战与时间胶囊'},
    {'key': 'Ac1', 'name': '动机导向', 'low': '避险为先', 'mid': '混合动机', 'high': '成果成长驱动',
     'proxy': '非工资收入占比'},
    {'key': 'Ac2', 'name': '决策风格', 'low': '决策犹豫', 'mid': '正常犹豫', 'high': '果断不回头',
     'proxy': '冲动消费率'},
    {'key': 'Ac3', 'name': '执行模式', 'low': '拖延到死线', 'mid': '看时机发挥', 'high': '强推进欲',
     'proxy': '冷静室决策率'},
    {'key': 'So1', 'name': '社交主动性', 'low': '慢热被动', 'mid': '弹性社交', 'high': '主动打开场子',
     'proxy': '人情+娱乐笔数占比'},
    {'key': 'So2', 'name': '人际边界感', 'low': '想亲近融合', 'mid': '看对象调节', 'high': '边界感强',
     'proxy': '人情笔均金额'},
    {'key': 'So3', 'name': '表达与真实度', 'low': '直接不绕', 'mid': '看气氛说话', 'high': '分层发放真实感',
     'proxy': '心情记录率'},
]
SBTI_DIM_ORDER = [d['key'] for d in SBTI_DIMS]
SBTI_DIM_MAP = {d['key']: d for d in SBTI_DIMS}
SBTI_LEVEL_VALUE = {'L': 1, 'M': 2, 'H': 3}
SBTI_LEVEL_LABEL = {'L': '低', 'M': '中', 'H': '高'}

# 25 个标准人格 + 2 个特殊人格。pattern 顺序：S1-S2-S3 / E1-E2-E3 / A1-A2-A3 / Ac1-Ac2-Ac3 / So1-So2-So3
SBTI_TYPES = [
    {'code': 'CTRL', 'name': '拿捏者', 'tagline': '怎么样，被我拿捏了吧？',
     'pattern': 'HHH-HMH-MHH-HHH-MHM', 'rarity': 'SR', 'share': '3.2%',
     'traits': ['计划表永远比别人的细', '混乱里第一个站出来收拾', '对「失控」过敏'],
     'desc': '恭喜您，您测出了全中国最为罕见的人格，您是宇宙熵增定律的天然反抗者！全世界所谓成功人士里，99.99%都是您的拙劣模仿者。CTRL人格，是行走的人形自走任务管理器，普通人眼中的「规则」，在您这里只是出厂的基础参数设置；凡人所谓的「计划」，对您而言不过是心血来潮的随手涂鸦。拥有一个CTRL朋友意味着什么？意味着你的人生导航系统会变得更加精准、高效。因为CTRL最会拿捏了。CTRL会在你人生列车即将脱轨的前一秒，用一个「Ctrl+S」帮你硬核存档，再用一套无法拒绝的逻辑把你强行拽回正轨。他们是你混乱生活最后的备份盘，是宇宙崩塌前唯一还亮着的那个重启键。'},
    {'code': 'ATM-er', 'name': '送钱者', 'tagline': '你以为我很有钱吗？',
     'pattern': 'HHH-HHM-HHH-HMH-MHL', 'rarity': 'SR', 'share': '3.5%',
     'traits': ['习惯性先替别人兜底', '付出很少被记账', '累了也不说'],
     'desc': '恭喜您，您竟然测出了这个世界上最稀有的人格。您或将成为金融界的未解之谜——是的，ATM-er不一定真的「送钱」，但可能永远在「支付」。支付时间、支付精力、支付耐心、支付一个本该安宁的夜晚。因此像一部老旧但坚固的ATM机，插进去的是别人的焦虑和麻烦，吐出来的是「没事，有我」的安心保证。您的人生就是一场盛大的、无人喝彩的单人付账秀。您竟用磐石般的可靠，承受了瀑布般的索取，偶尔夜深人静才会对着账单——可能是精神上的——发出一声叹息：我这该死的、无处安放的责任心啊。'},
    {'code': 'Dior-s', 'name': '屌丝', 'tagline': '等着我屌丝逆袭。',
     'pattern': 'MHM-MMH-MHM-HMH-LHL', 'rarity': 'N', 'share': '6.4%',
     'traits': ['看穿消费主义的套路', '不追风口，也不焦虑', '快乐成本极低'],
     'desc': '恭喜！您并非屌丝，您是犬儒主义先贤第欧根尼失散多年的精神传人，因为屌丝的全称是Diogenes\' Original Realist-sage。Dior-s人格，是对当代消费主义陷阱和成功学PUA最彻底的蔑视。他们不是「不求上进」，而是早已看穿一切「上进」的尽头不过是更高级的牢房。屌丝有着大智慧。当别人在追逐风口，被时代的巨浪拍得七荤八素时，Dior-s早已在自己的精神木桶里晒着太阳，达到了「人桶合一」的至高境界。他们信奉的不是空话，是经过亿万次实践检验的物理法则与生物本能：一、躺着比站着舒服；二、饭点到了就得干饭。'},
    {'code': 'BOSS', 'name': '领导者', 'tagline': '方向盘给我，我来开。',
     'pattern': 'HHH-HMH-MMH-HHH-LHL', 'rarity': 'SR', 'share': '3.1%',
     'traits': ['默认自己是决策中心', '效率是信仰', '对自己比对别人狠'],
     'desc': 'BOSS是一个手里永远拿着方向盘的人。哪怕油箱已经亮了红灯，哪怕导航在胡说八道，你都会面无表情地说一句：我来开。然后真的把车开到了目的地。该人格拥有独立的物理法则——永恒向上定律。BOSS人格看世界，就像玩通关了的玩家在看新手教程。效率是他们的信仰，秩序是他们的呼吸。他们不是「自带领袖气场」，他们本身就是人形的气场发生器，方圆五米内，空气都会自动变得严肃而高效。他们眼中的「自我突破」，约等于普通人眼中的「自虐」。今天掌握一门新语言，明天考下一个专业证书，后天就计划殖民火星。你说这太卷了，他会用一种看弱鸡的眼神看着你：不是我太狠，是你太松。'},
    {'code': 'THAN-K', 'name': '感恩者', 'tagline': '我感谢苍天！我感谢大地！',
     'pattern': 'MHM-HMM-HHM-MMH-MHL', 'rarity': 'N', 'share': '6.2%',
     'traits': ['总能找到感谢的理由', '情绪自给自足', '把坏事翻译成好事'],
     'desc': '恭喜您，您测出了全中国最为罕见的人格。您应当感谢我！感谢您在此刻拥有了生命的滋润！倘若您上班路上堵车了？您也应当说一句：我感谢这次堵车，它让我有更多时间聆听这首美妙的歌曲，并欣赏窗外每一张因焦虑而扭曲的脸庞，让我更珍惜内心的平静。是的，THAN-K拥有温润如玉的性格和海纳百川的胸怀。他们眼中的世界没有完全的坏人，只有「尚未被感恩光芒照耀到的朋友」。拥有一个THAN-K朋友，就像身边多了一个永不枯竭的正能量发射塔。TA甚至能帮你从墙角的霉斑里发现一幅梵高风格的星空图。'},
    {'code': 'OH-NO', 'name': '哦不人', 'tagline': '哦不！我怎么会是这个人格？！',
     'pattern': 'HHL-LMH-LHH-HHM-LHL', 'rarity': 'SSR', 'share': '1.8%',
     'traits': ['提前彩排所有坏结果', '对边界有洁癖', '把风险掐死在萌芽'],
     'desc': '「哦不！」并非恐惧的尖叫，而是一种顶级的智慧。当普通人看到一个杯子放在桌沿，哦不人看到的是一场由「水渍-短路-火灾-全楼疏散-经济损失-蝴蝶效应-世界末日」构成的灾难史诗。于是，伴随着一声发自灵魂深处的Oh, no!，他们会以迅雷不及掩耳之势把杯子挪到桌子正中央，然后再垫上一张吸水杯垫。哦不人对「边界」有一种近乎偏执的尊重：你的就是你的，我的就是我的。所有意外和风险都已经在他的「Oh, no!」声中，被扼杀在了萌芽状态。他们是秩序的守护神，是混乱世界里最后那批神经绷得很直的体面人。'},
    {'code': 'GOGO', 'name': '行者', 'tagline': 'gogo go~ 出发咯',
     'pattern': 'HHM-HMH-MMH-HHH-MHM', 'rarity': 'R', 'share': '4.7%',
     'traits': ['想到就做，不预演', '清单只有一个状态：已完成', '不太纠结意义'],
     'desc': '经研究发现，GOGO人格的大脑构造与常人有根本性不同。GOGO活在一个极致的「所见即所得」世界里，人生信条简单粗暴到令人发指：只要我闭上眼睛，天就是黑的；只要我把钱都花了，我就没有钱了；只要我站在斑马线上，我现在就是行人了。逻辑完美闭环，根本无法反驳。别人还在为「先有鸡还是先有蛋」而辩论，GOGO行者已经把鸡和蛋一起做成了一盘「鸡生蛋，蛋生鸡之终极奥义盖浇饭」。他们不是在「解决问题」，他们是在「清除待办事项」。对他们来说，世界上只有两种状态：已完成，和即将被我完成。'},
    {'code': 'SEXY', 'name': '尤物', 'tagline': '您就是天生的尤物！',
     'pattern': 'HMH-HHL-HMM-HMM-HLH', 'rarity': 'SR', 'share': '3.6%',
     'traits': ['存在感天生超标', '不需要卖力表达', '把日子过成装饰'],
     'desc': '当您走进一个房间，照明系统会自动将您识别为天生的尤物，并自觉调暗亮度，以避免能源浪费。当您微笑时，您就变成了微笑着的尤物，周围的空气湿度也会显著下降，因为水蒸气都凝结成了人眼中的爱心。无论是谁，都容易对您的存在产生一种超标的注意力。传说，如果有足够多的SEXY人格聚集在一起开派对，其释放出的综合魅力能量足以暂时扭曲时空结构，让参加者产生「时间变慢了」的幸福错觉。他们不需要卖力表达，很多时候，单是存在本身就已经很像一篇华丽到过分的赋。'},
    {'code': 'LOVE-R', 'name': '多情者', 'tagline': '爱意太满，现实显得有点贫瘠。',
     'pattern': 'MLH-LHL-HLH-MLM-MLH', 'rarity': 'SR', 'share': '3.4%',
     'traits': ['情绪分辨率极高', '容易为小事动容', '一直在找同频的人'],
     'desc': 'LOVE-R人格像远古神话时代幸存至今的珍稀物种，其存在概率比你在马桶里钓到作者胳膊的概率还低。您简直是这个钢铁森林时代最后的、也是最不合时宜的吟游诗人。因为您的情感处理器不是二进制的，而是彩虹制的。一片落叶，在常人眼里只是「秋天来了」，在LOVE-R眼中，则是一场关于轮回、牺牲与无言之爱的十三幕悲喜剧。您内心世界像一座永不关门的主题公园，一生都在寻找那个能看懂园区地图、并愿意陪你坐旋转木马直到宇宙尽头的灵魂伴侣。'},
    {'code': 'MUM', 'name': '妈妈', 'tagline': '或许...我可以叫你妈妈吗....?',
     'pattern': 'MMH-MHL-HMM-LMM-HLL', 'rarity': 'R', 'share': '5.1%',
     'traits': ['先感知别人的情绪', '照顾人比照顾自己熟练', '对自己总是打折'],
     'desc': '恭喜您，您测出了全中国最稀有的妈妈人格。是的，在混沌未开、时间尚无姓名之前，在第一颗恒星打出第一个嗝之前，就已经有了妈妈。妈妈人格的底色是温柔，擅长感知情绪，具有超强共情力，知道什么时候该停下来，什么时候该对自己说一句「算了」。妈妈像一个医生，治愈了别人的不开心。只可惜，当妈妈落泪时，TA给自己的药，剂量总是比给别人小一号。MUM对自己的温柔，常常打了折。'},
    {'code': 'FAKE', 'name': '伪人', 'tagline': '已经，没有人类了。',
     'pattern': 'HLM-MML-MLM-MLM-HLH', 'rarity': 'R', 'share': '4.9%',
     'traits': ['场合切换毫无延迟', '面具戴久了成了本体', '很难说清哪个是真的自己'],
     'desc': 'SCP基金会紧急报告：项目编号SCP-CN-████「伪人」。在社交场合，伪人是八面玲珑的存在，因为他们切换人格面具比切换手机输入法还快。上一秒还是推心置腹的铁哥们模式，下一秒领导来了，瞬间切换成沉稳可靠好员工模式，连脸上的光泽度和卷曲度都会发生微调。你以为你交到了一个真心懂你的朋友？醒醒。你只是幸运地遇到了一个善于伪装、高性能的仿生人罢了。夜深人静时，伪人把面具一层层摘下来，最后才发现，面具下空得很，正是这些面具构成了自己。'},
    {'code': 'OJBK', 'name': '无所谓人', 'tagline': '我说随便，是真的随便。',
     'pattern': 'MMH-MMM-HML-LMM-MML', 'rarity': 'N', 'share': '7.3%',
     'traits': ['口头禅是「都行」', '不为选择消耗自己', '淡定得让人有点恼'],
     'desc': '让我们直面这个词的粗犷本质：OJBK。这已经不是一种人格，而是一种统治哲学。当凡人面临「中午吃米饭还是面条」的世纪抉择时，大脑在激烈燃烧卡路里；而OJBK人格，会用一种批阅奏章般的淡然，轻飘飘地吐出两个字：都行。这不是没主见，这是在告诉你：尔等凡俗的选择，于朕而言，皆为蝼蚁。为什么不争执？因为跟草履虫辩论宇宙的未来毫无意义。为什么不较真？因为帝王不会在意脚下的尘埃是往左飘还是往右飘。'},
    {'code': 'MALO', 'name': '吗喽', 'tagline': '人生是个副本，而我只是一只吗喽。',
     'pattern': 'MLH-MHM-MLH-MLH-LMH', 'rarity': 'R', 'share': '4.8%',
     'traits': ['规则能绕就绕', '脑洞比计划多', '主打情绪稳定'],
     'desc': '朋友，你不是「童心未泯」，你压根就没进化。你的灵魂还停留在那个挂在树上荡秋千、看见香蕉就两眼放光的快乐时代。当人类祖先决定从树上下来、学会直立行走、穿上西装打领带时，吗喽人格的祖先在旁边的大树上看着他们，挠了挠屁股，嘴里发出一声不屑的「吱」。他们看透了一切：所谓的「文明」，不过是一场最无聊、最不好玩的付费游戏。规则偶尔是可以打破的，天花板是用来倒挂的，会议室是用来表演后空翻的。MALO本身就是一个从巨大脑洞里掉出来、忘了关门的奇思妙想。'},
    {'code': 'JOKE-R', 'name': '小丑', 'tagline': '原来我们都是小丑。',
     'pattern': 'LLH-LHL-LML-LLL-MLM', 'rarity': 'SSR', 'share': '1.5%',
     'traits': ['气氛组常驻', '用大笑盖住别的声音', '越热闹越孤单'],
     'desc': '请注意，JOKE-R人格不是一个「人」，更像一个把笑话穿在身上的小丑。你打开一层，是个笑话；再打开一层，是个段子；你一层层打开，直到最后，你发现最里面……是空的，只剩下一点微弱的回声在说：哈，没想到吧。JOKE-R是社交场合的气氛组组长兼唯一指定火力输出。有他们在，场子就不会冷。所有人前仰后合地笑着，而笑得最开心的，往往也是他们自己——用最大的笑声，盖住心碎的声音。'},
    {'code': 'WOC!', 'name': '握草人', 'tagline': '卧槽，我怎么是这个人格？',
     'pattern': 'HHL-HMH-MMH-HHM-LHH', 'rarity': 'SR', 'share': '3.3%',
     'traits': ['表面大惊小怪，后台冷静', '只围观不掺和', '看破不说破'],
     'desc': '我们发现了一种神奇的生物——WOC!人。他们拥有两种完全独立的操作系统：一个叫「表面系统」，负责发出「我操」「牛逼」「啊？」等一系列大惊小怪的拟声词；另一个叫「后台系统」，负责冷静分析：嗯，果然不出我所料。WOC!人只会卧槽，不会多管闲事，因为他们深知，给傻逼讲道理，就像扶着烂泥上墙，不仅浪费体力，还弄自己一手屎。所以他们选择，握着一根智慧的大草，用一声饱含深情的「WOC！」来为这个疯狂的世界献上最高敬意。'},
    {'code': 'THIN-K', 'name': '思考者', 'tagline': '已深度思考100s。',
     'pattern': 'HHL-HMH-MLH-MHM-LHH', 'rarity': 'SR', 'share': '3.2%',
     'traits': ['凡事先问为什么', '信息要过三道筛', '独处是在整理硬盘'],
     'desc': '经研究发现，THIN-K人格的大脑构造与常人有根本性不同。正如名称所示，您的大脑长时间处于思考状态。您十分会审判信息，注重论点、论据、逻辑推理、潜在偏见，乃至「作者本人三代以内思想背景调查报告」的全套材料。在这个信息爆炸的时代，您绝不会轻易盲从，会在关系中衡量利弊，也十分捍卫自己的自我空间。当别人看到您独处时在发呆？愚蠢，那不是发呆，那是您的大脑正在对今天接收到的所有信息进行分类、归档和销毁。'},
    {'code': 'SHIT', 'name': '愤世者', 'tagline': '这个世界，构石一坨。',
     'pattern': 'HHL-HLH-LMM-HHM-LHH', 'rarity': 'SSR', 'share': '1.7%',
     'traits': ['嘴上嫌弃，手上干活', '一边骂一边收拾烂摊子', '第二天照常上班'],
     'desc': '恭喜您，SHIT人格是宇宙中已知的唯一一种稀有人格。所谓狗屎，并不是在抱怨，而是在进行一种神秘仪式。SHIT的行为模式是一场惊天动地的悖论戏剧。嘴上：这个项目简直是屎。手上：默默打开Excel，开始建构函数模型和甘特图。嘴上：这帮同事都是shit。手上：在同事搞砸之后，一边烦着，一边熬夜把烂摊子收拾得明明白白。嘴上：这个世界就是一坨shit，赶紧毁灭吧。手上：第二天早上七点准时起床，挤上shit一样的地铁，去干那份shit一样的工作。别怕，那不是世界末日的警报，那是他马上要开始拯救世界的冲锋号。'},
    {'code': 'ZZZZ', 'name': '装死者', 'tagline': '我没死，我只是在睡觉。',
     'pattern': 'MHL-MLH-LML-MML-LHM', 'rarity': 'R', 'share': '5.3%',
     'traits': ['消息 99+ 也能不动', '死线前爆发', '不做就不会错'],
     'desc': '恭喜您，您测出了全中国最稀有的装死人格。群里99+条消息您可以视而不见，但当有人发出「@全体成员还有半小时就截止了」的最后通牒时，您也许会像刚从千年古墓里苏醒一样，缓缓地敲出一个「收到」，然后在29分钟内，交出一份虽然及格的答卷。是的，直到「死线」这个唯一的、最高权限的指令出现，您就真正爆发了，不鸣则已，一鸣惊人。您向宇宙证明了一个真理：有时什么都不做，就不会做错。'},
    {'code': 'POOR', 'name': '贫困者', 'tagline': '我穷，但我很专。',
     'pattern': 'HHL-MLH-LMH-HHH-LHL', 'rarity': 'SSR', 'share': '1.4%',
     'traits': ['把精力压成一束激光', '不重要的全部降噪', '认准的事钻到底'],
     'desc': '恭喜您，您测出了【POOR-贫困者】。这个「贫困」不是钱包余额的判决书，更像一种欲望断舍离后的资源再分配。别人把精力撒成漫天二维码，你把精力压成一束激光，照哪儿，哪儿就开始冒烟。POOR的世界很简单：不重要的东西一律降噪，重要的东西狠狠干到底。热闹、社交、虚荣、到处刷存在感？抱歉，没空。你不是资源少，你是把资源全部灌进了一个坑里，所以看起来像贫困，实际上像矿井。一旦某件事被你认定值得钻，外界再吵也只是背景杂音。'},
    {'code': 'MONK', 'name': '僧人', 'tagline': '没有那种世俗的欲望。',
     'pattern': 'HHL-LLH-LLM-MML-LHM', 'rarity': 'SR', 'share': '3.5%',
     'traits': ['个人空间神圣不可侵犯', '欲望淡到近乎没有', '不黏不缠'],
     'desc': '当别人在KTV里参悟爱与恨的纠缠，MONK人格选择在家中参悟一份大道。MONK已然看破红尘，不希望闲人来扰其清修、破其道行。MONK的个人空间，是他们的结界，是他们的须弥山，是他们的绝对领域，神圣不可侵犯。踏入者，会感受到一种来自灵魂深处的窒息感。MONK们不黏不缠，因为在他们的世界观里，万物皆有其独立轨道。行星与行星之间保持着亿万公里的距离，才构成和谐宇宙，人与人之间为什么不行？'},
    {'code': 'IMSB', 'name': '傻者', 'tagline': '认真的么？我真的是傻逼么？',
     'pattern': 'LLM-LMM-LLL-LLL-MLM', 'rarity': 'SR', 'share': '3.8%',
     'traits': ['内心两个小人天天打架', '想得多做得少', '行动力耗在内耗里'],
     'desc': '恭喜您！您根本不在人类范畴内！您测出了百万年一遇的【IMSB】人格。IMSB人格的大脑里住着两个不死不休的究极战士：一个叫「我他妈冲了！」，另一个叫「我是个傻逼！」。当IMSB面对一个有好感的人时，前者会说：冲啊！去要微信！去约饭！爱要大声说出来！后者接着说：人家凭什么看得上你？你去了就是自取其辱！最终结果：盯着对方背影直到消失，然后掏出手机搜索「如何克服社交恐惧症」。IMSB不是真的傻，只是您的内心戏，可能比漫威宇宙所有电影加起来都长。'},
    {'code': 'SOLO', 'name': '孤儿', 'tagline': '我哭了，我怎么会是孤儿？',
     'pattern': 'LML-LLH-LHL-LML-LHM', 'rarity': 'SR', 'share': '3.3%',
     'traits': ['先建墙再谈关系', '刺是保护不是攻击', '渴望被留下又怕受伤'],
     'desc': '恭喜您，您测出了全中国最稀有的【SOLO-孤儿】人格。别急着哭，国王的加冕仪式，通常都是一个人。孤儿的自我价值感偏低，因此有时主动疏远他人，孤儿们在自己的灵魂外围建起了一座名为「莫挨老子」的万里长城。每一块砖，都是过去的一道伤口。孤儿就像一只把所有软肋都藏起来，然后用最硬的刺对着世界的刺猬。那满身的尖刺不是攻击，那是一句句说不出口的「别过来，我怕你也受伤」和「求求你，别离开」。'},
    {'code': 'FUCK', 'name': '草者', 'tagline': '操！这是什么人格？',
     'pattern': 'MLL-LHL-LLM-MLL-HLH', 'rarity': 'SSR', 'share': '1.6%',
     'traits': ['规则对他无效', '情绪只有两个档位', '生命力旺盛到扎手'],
     'desc': '恭喜您！您根本不在人类范畴内！您测出了百万年一遇的【FUCK】人格。人类文明城市里，出现了一株无法被任何除草剂杀死的、具有超级生命力的人形野草——那就是草者人格。它的学名，就叫FUCK。在FUCK的世界观里，世俗规则简直毫无意义，并且FUCK的情绪开关是物理拨片式的：FUCK YEAH和FUCK OFF。FUCK追求的不只是当下快感，也在追求一种在体内横冲直撞的生命力。当所有人都被驯化成了温顺家禽，FUCK则是荒野上最后那一声狼嚎。'},
    {'code': 'DEAD', 'name': '死者', 'tagline': '我，还活着吗？',
     'pattern': 'LLL-LLM-LML-LLL-LHM', 'rarity': 'SSR', 'share': '1.3%',
     'traits': ['对什么都提不起劲', '看透了也就不争了', '沉默是最大的抗议'],
     'desc': '恭喜您，您测出了全中国最为罕见的人格，只是「死者」这个名字实在有点晦气，所以也可以叫：Don\'t Expect Any Drives。死者已经看透了那些无意义的哲学思考，因此显得对一切「失去」了兴趣。死者们看世界的眼神，就像一位顶级玩家通关了所有主线、支线、隐藏任务，删档重开了999次之后，终于发现：这游戏压根就没意思。死者是超越了欲望和目标的终极贤者。他们的存在，就是对这个喧嚣世界最沉默也最彻底的抗议。'},
    {'code': 'IMFW', 'name': '废物', 'tagline': '我真的...是废物吗？',
     'pattern': 'LLH-LHL-LML-LLL-MLL', 'rarity': 'SSR', 'share': '1.2%',
     'traits': ['自尊薄得像纸', '能精准找到最可靠的人', '给一颗糖还一片亮晶晶'],
     'desc': '恭喜您，您测出的不是一个普通人格，您是一种极其珍稀的、仅占世界人口0.0001％的——【废物】。废物们的自尊通常有些脆弱，缺乏安全感，偶尔也会缺乏主见，因此这种人格能精确地感知到周围最强的那个WiFi信号——也就是他们心里最可靠的人。走进【废物】人格的生活，就像走进了一个顶级兰花温室：需要精确控制温度、湿度，以及每天定时进行「我爱你」的言语光合作用。给废物一颗糖，他们会还你一个完全信任你、亮晶晶的眼神。你未必是废物，你只是太没防备，太容易认真。'},
]

# 特殊人格：不参与距离匹配，只在特定条件下覆写结果
SBTI_SPECIAL_TYPES = [
    {'code': 'HHHH', 'name': '傻乐者', 'tagline': '哈哈哈哈哈哈。',
     'pattern': '', 'rarity': 'N', 'share': '7.8%', 'special': 'fallback',
     'traits': ['脑回路无法归类', '烦恼不过夜', '笑点极低'],
     'desc': '恭喜您！由于您的思维回路过于清奇，标准人格库已全面崩溃。第一人格匹配率只有60％以下时，系统才会为您强制匹配这个人格——【HHHH-傻乐者】。这个人格有什么特质？哈哈哈哈哈哈哈哈哈哈哈哈！对不起，这就是全部的特质了。您可以查看十五维度进行不专业的评估，实在是抱歉！作者设置人格时没有考虑全面，因此才会出现这样的状况。哈哈哈哈哈哈……笑着笑着，我便哭了出来。怎么会有人的脑回路这么新奇。'},
    {'code': 'DRUNK', 'name': '酒鬼', 'tagline': '烈酒烧喉，不得不醉。',
     'pattern': '', 'rarity': 'SSR', 'share': '0.5%', 'special': 'drink_gate',
     'traits': ['保温杯里不是白开水', '饭桌上最会聊', '第二天上午十点最清醒'],
     'desc': '您为什么走路摇摇晃晃？您为什么总是情绪高涨？您为什么看东西是重影的？因为您体内流淌的不是血液，是美味的五粮液！是国窖1573！是江小白！是陕西五粮液！哦，美味的白酒，每一滴都在燃烧，都在沸腾。您是否已经习惯了将白酒灌入保温杯，当作白开水一饮而下？多么伟大的白酒！它让您在饭桌上谈笑风生，在厕所里抱着马桶忏悔人生；它让您觉得自己是夜场诗人，是宇宙中心那团不灭的火，直到第二天上午十点，您的头像裂开的核桃，嘴角挂着食物残渣，灵魂缩在角落里。您终于明白，昨晚那个高谈阔论、拍桌怒吼的人，已经成为了一个酒鬼。'},
]

SBTI_ALL_TYPES = SBTI_TYPES + SBTI_SPECIAL_TYPES
SBTI_TYPE_MAP = {t['code']: t for t in SBTI_ALL_TYPES}
SBTI_RARITY_LABEL = {'SSR': '超稀有', 'SR': '稀有', 'R': '少见', 'N': '常见'}
SBTI_MAX_DISTANCE = 30          # 15 维 × 每维最大差 2
SBTI_FALLBACK_SIMILARITY = 60   # 低于此值兜底 HHHH

# 阈值集中在此，便于后续调参；每个数字都对应一个可观测信号
SBTI_THRESHOLDS = {
    'savings_high': 30, 'savings_low': 0,
    'note_high': 60, 'note_low': 20,
    'long_vs_quick_gap': 10, 'quick_vs_long_gap': 15,
    'neg_high': 25, 'neg_low': 50, 'neg_min_samples': 3,
    'gift_high': 15, 'gift_low': 5,
    'variety_high_max': 3, 'variety_low_min': 7,
    'credit_high': 50,
    'limit_over_low': 2,
    'challenge_rate_high': 70, 'capsule_high': 2,
    'side_income_high': 15,
    'impulse_high': 10, 'impulse_low': 20,
    'cooling_decided_min': 2, 'cooling_skip_high': 60, 'cooling_skip_low': 20,
    'social_high': 20, 'social_low': 5,
    'gift_avg_high': 1.5, 'gift_avg_low': 0.7,
    'mood_high': 60, 'mood_low': 20,
}


def sbti_pattern_vector(pattern):
    """把 'HHH-HMH-...' 转成 15 个数值（L=1 / M=2 / H=3）。"""
    return [SBTI_LEVEL_VALUE[c] for c in pattern if c in SBTI_LEVEL_VALUE]


def sbti_level(value, high, low):
    """区间左闭右开：value >= high 判 H，value < low 判 L，其余 M。"""
    if value >= high:
        return 'H'
    if value < low:
        return 'L'
    return 'M'


def sbti_signals(conn, today=None):
    """把账本里能观测到的行为信号一次性算出来，供 15 维推演使用。"""
    today = today or date.today()
    first = (today.replace(day=1) - timedelta(days=31 * 5)).replace(day=1).isoformat()
    rows = [dict(r) for r in conn.execute(
        'SELECT kind, amount, category, mood, impulse, note FROM transactions WHERE tx_date>=?',
        (first,)).fetchall()]
    expenses = [r for r in rows if r['kind'] == 'expense']
    incomes = [r for r in rows if r['kind'] == 'income']
    total_expense = round(sum(float(r['amount']) for r in expenses), 2)
    total_income = round(sum(float(r['amount']) for r in incomes), 2)
    expense_count = len(expenses)

    by_cat, cnt_cat = {}, {}
    for r in expenses:
        by_cat[r['category']] = by_cat.get(r['category'], 0.0) + float(r['amount'])
        cnt_cat[r['category']] = cnt_cat.get(r['category'], 0) + 1

    def share(cats):
        return sum(by_cat.get(c, 0.0) for c in cats) / total_expense * 100 if total_expense else 0.0

    def count_share(cats):
        return sum(cnt_cat.get(c, 0) for c in cats) / expense_count * 100 if expense_count else 0.0

    impulse_amount = round(sum(float(r['amount']) for r in expenses if r['impulse']), 2)
    note_count = sum(1 for r in expenses if (r['note'] or '').strip())
    mood_count = sum(1 for r in expenses if r['mood'] in MOOD_MAP)
    neg_count = sum(1 for r in expenses if r['mood'] in ('anxious', 'sad', 'angry'))

    # 信用卡杠杆：愿意用未来的钱，是对「以后还得上」的信任
    accounts = all_accounts(conn)
    credit_util = 0.0
    credit_cards = 0
    for a in accounts:
        limit = float(a.get('credit_limit') or 0)
        if a.get('card_type') == 'credit' and limit > 0:
            credit_cards += 1
            credit_util = max(credit_util, float(a.get('credit_used') or 0) / limit * 100)

    # 月限额遵守：本月用量超过限额的账户数
    usage = month_usage(conn, today.strftime('%Y-%m'))
    limited = [a for a in accounts if float(a.get('monthly_limit') or 0) > 0 and a.get('active')]
    over_limit = sum(1 for a in limited
                     if float(usage.get(a['id'], 0)) > float(a['monthly_limit']))

    # 冷静室：忍住率体现「把想法落到决定」的执行力
    cooling = cooling_payload(conn, today)['items']
    skipped = len([i for i in cooling if i['status'] == 'skipped'])
    bought = len([i for i in cooling if i['status'] == 'bought'])
    decided = skipped + bought

    # 无支出挑战与时间胶囊：为未来设过目标
    challenges = challenge_payload(conn, today)['items']
    elapsed_challenges = [c for c in challenges if c['elapsed_days'] > 0]
    challenge_rate = (sum(c['success_rate'] for c in elapsed_challenges) / len(elapsed_challenges)
                      if elapsed_challenges else 0.0)
    capsules = conn.execute('SELECT COUNT(*) n FROM time_capsules').fetchone()['n']

    side_income = sum(float(r['amount']) for r in incomes if r['category'] in ('兼职', '投资收入'))

    gift_count = cnt_cat.get('人情', 0)
    gift_amount = by_cat.get('人情', 0.0)

    return {
        'total_expense': total_expense, 'total_income': total_income,
        'expense_count': expense_count,
        'savings_rate': round(((total_income - total_expense) / total_income * 100)
                              if total_income else 0.0, 1),
        'impulse_rate': round(impulse_amount / total_expense * 100 if total_expense else 0.0, 1),
        'note_ratio': round(note_count / expense_count * 100 if expense_count else 0.0, 1),
        'mood_ratio': round(mood_count / expense_count * 100 if expense_count else 0.0, 1),
        'mood_count': mood_count,
        'neg_ratio': round(neg_count / mood_count * 100 if mood_count else 0.0, 1),
        'long_share': round(share(['教育', '医疗', '居家']), 1),
        'quick_share': round(share(['娱乐', '购物']), 1),
        'gift_share': round(share(['人情']), 1),
        'gift_count_share': round(count_share(['人情']), 1),
        'social_count_share': round(count_share(['人情', '娱乐']), 1),
        'gift_avg': round(gift_amount / gift_count, 2) if gift_count else 0.0,
        'overall_avg': round(total_expense / expense_count, 2) if expense_count else 0.0,
        'category_variety': len([c for c in cnt_cat if cnt_cat[c] > 0]),
        'credit_util': round(credit_util, 1), 'credit_cards': credit_cards,
        'limited_accounts': len(limited), 'over_limit': over_limit,
        'cooling_skipped': skipped, 'cooling_bought': bought, 'cooling_decided': decided,
        'cooling_skip_rate': round(skipped / decided * 100 if decided else 0.0, 1),
        'challenge_rate': round(challenge_rate, 1), 'challenge_count': len(elapsed_challenges),
        'capsule_count': capsules,
        'side_income_share': round(side_income / total_income * 100 if total_income else 0.0, 1),
    }


def sbti_dimensions(sig):
    """按 15 维逐一推演。每维返回等级、原始信号文案与「证据是否充足」。"""
    t = SBTI_THRESHOLDS
    dims = []

    def add(key, level, evidence, enough=True):
        d = SBTI_DIM_MAP[key]
        dims.append({'key': key, 'name': d['name'], 'level': level,
                     'value': SBTI_LEVEL_VALUE[level],
                     'level_label': SBTI_LEVEL_LABEL[level],
                     'level_desc': d[{'L': 'low', 'M': 'mid', 'H': 'high'}[level]],
                     'proxy': d['proxy'], 'evidence': evidence, 'enough': enough})

    # S1 自尊自信 ← 结余率
    add('S1', sbti_level(sig['savings_rate'], t['savings_high'], t['savings_low']),
        f"结余率 {sig['savings_rate']:.1f}%")
    # S2 自我清晰度 ← 备注填写率
    add('S2', sbti_level(sig['note_ratio'], t['note_high'], t['note_low']),
        f"备注填写率 {sig['note_ratio']:.1f}%")
    # S3 核心价值 ← 长期投入 vs 即时满足
    gap = sig['long_share'] - sig['quick_share']
    add('S3', 'H' if gap >= t['long_vs_quick_gap'] else ('L' if -gap >= t['quick_vs_long_gap'] else 'M'),
        f"教育+医疗+居家 {sig['long_share']:.0f}% / 娱乐+购物 {sig['quick_share']:.0f}%")
    # E1 依恋安全感 ← 负向心情占比（样本不足按中性）
    if sig['mood_count'] < t['neg_min_samples']:
        add('E1', 'M', f"只有 {sig['mood_count']} 笔支出记了心情，样本不足", False)
    else:
        add('E1', 'H' if sig['neg_ratio'] < t['neg_high'] else ('L' if sig['neg_ratio'] >= t['neg_low'] else 'M'),
            f"焦虑/难过/生气 占心情记录 {sig['neg_ratio']:.0f}%")
    # E2 情感投入度 ← 人情支出占比
    add('E2', sbti_level(sig['gift_share'], t['gift_high'], t['gift_low']),
        f"人情支出占 {sig['gift_share']:.1f}%")
    # E3 边界与依赖 ← 支出分类跨度
    variety = sig['category_variety']
    add('E3', 'H' if variety <= t['variety_high_max'] else ('L' if variety >= t['variety_low_min'] else 'M'),
        f"用到 {variety} 个支出分类")
    # A1 世界观倾向 ← 信用额度使用率
    if not sig['credit_cards']:
        add('A1', 'L', '没有可用的信用卡额度', False)
    elif sig['credit_util'] <= 0:
        add('A1', 'L', f"{sig['credit_cards']} 张信用卡，额度一分没用")
    else:
        add('A1', 'H' if sig['credit_util'] >= t['credit_high'] else 'M',
            f"信用额度使用率 {sig['credit_util']:.0f}%")
    # A2 规则与灵活度 ← 月限额遵守
    if not sig['limited_accounts']:
        add('A2', 'M', '还没有账户设月限额，无法判断', False)
    else:
        add('A2', 'L' if sig['over_limit'] >= t['limit_over_low'] else ('H' if sig['over_limit'] == 0 else 'M'),
            f"{sig['limited_accounts']} 个限额账户中 {sig['over_limit']} 个超限")
    # A3 人生意义感 ← 挑战与时间胶囊
    if sig['challenge_count'] and sig['challenge_rate'] >= t['challenge_rate_high']:
        add('A3', 'H', f"无支出挑战成功率 {sig['challenge_rate']:.0f}%")
    elif sig['capsule_count'] >= t['capsule_high']:
        add('A3', 'H', f"写过 {sig['capsule_count']} 封时间胶囊")
    elif not sig['challenge_count'] and not sig['capsule_count']:
        add('A3', 'L', '没有挑战，也没有时间胶囊')
    else:
        add('A3', 'M', f"挑战 {sig['challenge_count']} 个 / 胶囊 {sig['capsule_count']} 封")
    # Ac1 动机导向 ← 非工资收入占比
    side = sig['side_income_share']
    add('Ac1', 'H' if side >= t['side_income_high'] else ('L' if side == 0 else 'M'),
        f"兼职+投资收入占 {side:.0f}%")
    # Ac2 决策风格 ← 冲动消费率
    add('Ac2', 'H' if sig['impulse_rate'] < t['impulse_high'] else ('L' if sig['impulse_rate'] >= t['impulse_low'] else 'M'),
        f"冲动消费占支出 {sig['impulse_rate']:.1f}%")
    # Ac3 执行模式 ← 冷静室决策率
    if sig['cooling_decided'] < t['cooling_decided_min']:
        add('Ac3', 'M', f"冷静室只有 {sig['cooling_decided']} 条决定记录，样本不足", False)
    else:
        rate = sig['cooling_skip_rate']
        add('Ac3', 'H' if rate >= t['cooling_skip_high'] else ('L' if rate <= t['cooling_skip_low'] else 'M'),
            f"冷静室 {sig['cooling_decided']} 次决定中忍住 {sig['cooling_skipped']} 次")
    # So1 社交主动性 ← 人情+娱乐笔数占比
    add('So1', sbti_level(sig['social_count_share'], t['social_high'], t['social_low']),
        f"人情+娱乐占支出笔数 {sig['social_count_share']:.1f}%")
    # So2 人际边界感 ← 人情笔均金额 vs 整体笔均
    if not sig['gift_avg']:
        add('So2', 'M', '没有人情支出，无法判断', False)
    else:
        ratio = sig['gift_avg'] / sig['overall_avg'] if sig['overall_avg'] else 0
        add('So2', 'H' if ratio >= t['gift_avg_high'] else ('L' if ratio <= t['gift_avg_low'] else 'M'),
            f"人情笔均 ¥{sig['gift_avg']:.0f} / 整体笔均 ¥{sig['overall_avg']:.0f}")
    # So3 表达与真实度 ← 心情记录率（记录得少 = 分层发放真实感）
    add('So3', 'H' if sig['mood_ratio'] < t['mood_low'] else ('L' if sig['mood_ratio'] >= t['mood_high'] else 'M'),
        f"心情记录率 {sig['mood_ratio']:.1f}%")
    return dims


def sbti_match(dims):
    """按原版规则做曼哈顿距离匹配：距离升序 → 精确命中降序 → 相似度降序。"""
    vector = [d['value'] for d in dims]
    ranked = []
    for t in SBTI_TYPES:
        target = sbti_pattern_vector(t['pattern'])
        distance = sum(abs(a - b) for a, b in zip(vector, target))
        exact = sum(1 for a, b in zip(vector, target) if a == b)
        similarity = max(0, int(round((1 - distance / SBTI_MAX_DISTANCE) * 100)))
        ranked.append({'code': t['code'], 'name': t['name'], 'distance': distance,
                       'exact': exact, 'similarity': similarity})
    ranked.sort(key=lambda r: (r['distance'], -r['exact'], -r['similarity']))
    return ranked


SBTI_MIN_EXPENSE_COUNT = 5  # 少于这么多笔支出就不下结论，避免用一两笔账单给人格下定论


def sbti_payload(conn, today=None):
    today = today or date.today()
    sig = sbti_signals(conn, today)
    dims = sbti_dimensions(sig)
    ranked = sbti_match(dims)
    best = ranked[0]
    fallback = best['similarity'] < SBTI_FALLBACK_SIMILARITY
    code = 'HHHH' if fallback else best['code']
    meta = SBTI_TYPE_MAP[code]

    # 状态沿用情绪账本的判定口径，与 SBTI 类型正交，只影响插画表情
    if sig['savings_rate'] >= 25 and sig['impulse_rate'] < 10:
        state = 'happy'
    elif sig['savings_rate'] < 10 or sig['impulse_rate'] >= 25:
        state = 'anxious'
    else:
        state = 'calm'

    models = []
    for m in SBTI_MODELS:
        picked = [d for d in dims if d['key'] in m['dims']]
        score = int(round(sum(d['value'] for d in picked) / len(picked) / 3 * 100)) if picked else 0
        models.append({'code': m['code'], 'name': m['name'], 'desc': m['desc'],
                       'score': score, 'levels': [d['level'] for d in picked]})

    pattern = '-'.join(''.join(d['level'] for d in dims[i:i + 3]) for i in range(0, 15, 3))
    weak = [d['name'] for d in dims if not d['enough']]
    evidence = [d['evidence'] for d in dims if d['enough']]

    catalog = [{'code': t['code'], 'name': t['name'], 'tagline': t['tagline'],
                'traits': t['traits'], 'desc': t['desc'], 'pattern': t['pattern'],
                'rarity': t['rarity'], 'rarity_label': SBTI_RARITY_LABEL.get(t['rarity'], ''),
                'share': t['share'], 'special': t.get('special', '')}
               for t in SBTI_ALL_TYPES]

    # 数据太少时不给结论：一两笔账单撑不起「你是 X 型」这种判断
    ready = sig['expense_count'] >= SBTI_MIN_EXPENSE_COUNT
    if not ready:
        return {
            'ready': False,
            'need': SBTI_MIN_EXPENSE_COUNT,
            'expense_count': sig['expense_count'],
            'type': None,
            'fallback': False,
            'pattern': pattern,
            'best': best,
            'similarity': 0,
            'distance': best['distance'],
            'exact': best['exact'],
            'dimensions': dims,
            'models': models,
            'top': [],
            'evidence': [],
            'note': f"需要至少 {SBTI_MIN_EXPENSE_COUNT} 笔支出才能推演",
            'types': catalog,
            'stats': sig,
        }

    note = ('有 ' + '、'.join(weak) + ' 这几维账本数据还不够，先按中性（M）处理') if weak else ''
    return {
        'ready': True,
        'need': SBTI_MIN_EXPENSE_COUNT,
        'expense_count': sig['expense_count'],
        'type': {'code': meta['code'], 'name': meta['name'], 'tagline': meta['tagline'],
                 'desc': meta['desc'], 'traits': meta['traits'], 'pattern': meta['pattern'],
                 'rarity': meta['rarity'], 'rarity_label': SBTI_RARITY_LABEL.get(meta['rarity'], ''),
                 'share': meta['share'], 'state': state, 'special': meta.get('special', '')},
        'fallback': fallback,
        'pattern': pattern,
        'best': best,
        'similarity': 0 if fallback else best['similarity'],
        'distance': best['distance'],
        'exact': best['exact'],
        'dimensions': dims,
        'models': models,
        'top': ranked[:3],
        'evidence': evidence,
        'note': note,
        'types': catalog,
        'stats': sig,
    }


# ---------------- 账单盲盒 ----------------

def blindbox_payload(conn, today=None):
    """历史上的今天。

    只匹配「往年同月同日」（月份与日期相同、年份早于今年）的记录，按日期倒序取最近的一年。
    没有命中就返回空状态，绝不把最近一笔或随机一笔塞进历史卡片。
    """
    today = today or date.today()
    month_day = today.strftime('%m-%d')

    row = conn.execute(
        'SELECT t.*, a.bank, a.card_name FROM transactions t LEFT JOIN accounts a ON a.id=t.account_id '
        'WHERE substr(t.tx_date,6,5)=? AND CAST(substr(t.tx_date,1,4) AS INTEGER)<? '
        'ORDER BY t.tx_date DESC, t.id DESC LIMIT 1',
        (month_day, today.year)).fetchone()
    if not row:
        years = [int(r['y']) for r in conn.execute(
            'SELECT DISTINCT substr(tx_date,1,4) y FROM transactions ORDER BY y DESC').fetchall()]
        return {'found': False, 'mode': 'empty', 'reason': 'no_history', 'month_day': month_day,
                'years_available': years,
                'message': f'往年今日（{month_day}）没有记录'}
    item = dict(row)
    d = datetime.strptime(item['tx_date'], '%Y-%m-%d').date()
    years_ago = max(1, today.year - d.year)
    return {'found': True, 'mode': 'history', 'reason': 'same_day', 'transaction': item,
            'year': d.year, 'years_ago': years_ago, 'days_ago': max(0, (today - d).days),
            'month_day': month_day, 'source_date': item['tx_date']}


# ---------------- AI 毒舌管家 ----------------

def build_roast_prompt(conn, month):
    ctx = build_fact_pack(conn, month)
    mood = mood_payload(conn, month)
    cooling = cooling_payload(conn)
    mood_line = '；'.join(
        f"{m['label']} {m['amount']:.2f} 元（{m['count']} 笔）"
        for m in mood['moods'] if m['count']) or '本月没有记录心情'
    lines = [
        '你是一个毒舌但善良的个人财务管家。请根据下面这份真实账本事实，写一段中文“月度财务吐槽”。',
        '',
        '要求：',
        '1. 毒舌、幽默，但不人身攻击、不制造焦虑、不说教。',
        '2. 只能引用【账本事实】里出现的数字和事实，禁止编造、换算或自行计算任何金额；没有依据的判断不要写。',
        '3. 必须严格使用三个二级标题：## 管家开场、## 本月审判、## 一句忠告。',
        '4. 250-400 字，短段落，不用 Markdown 表格；吐槽要落在这几笔具体消费或备注上，不要写通用模板句。',
        '5. 只有事实里确实存在“已超限”账户时才允许说超限；冲动消费为 0 时不要说“冲动消费”；'
        '结余率高时不要说“月光族/入不敷出”。',
        '',
        '【账本事实】',
        f"统计月份：{month}",
    ]
    lines.extend(_fact_common_lines(ctx))
    lines.extend([
        '【情绪与实验室数据】',
        f"冲动消费：{ctx['anomalies']['impulse_amount']:.2f} 元，占支出 {ctx['anomalies']['impulse_percent']:.1f}%；"
        f"心情记录覆盖率 {mood['mood_ratio']:.1f}%；{mood_line}",
        f"冷静室：{cooling['summary']['cooling_count']} 件冷却中，累计省下 {cooling['summary']['saved_total']:.2f} 元，"
        f"本月省下 {cooling['summary']['saved_month']:.2f} 元",
        '',
        '请直接输出吐槽正文，不要复述数据清单。',
    ])
    return '\n'.join(lines)


# ---------------- 备份 / 恢复 ----------------

RESTORE_LOCK = threading.Lock()


def build_backup_bytes():
    tmpdir = tempfile.mkdtemp(prefix='ledger-backup-')
    db_copy = os.path.join(tmpdir, 'ledger.db')
    src = connect()
    dst = sqlite3.connect(db_copy)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.write(db_copy, 'ledger.db')
        if os.path.isdir(COVER_DIR):
            for name in sorted(os.listdir(COVER_DIR)):
                path = os.path.join(COVER_DIR, name)
                if os.path.isfile(path):
                    zf.write(path, f'covers/{name}')
    shutil.rmtree(tmpdir, ignore_errors=True)
    buf.seek(0)
    return buf


def restore_from_zip(blob):
    tmpdir = tempfile.mkdtemp(prefix='ledger-restore-')
    try:
        zip_path = os.path.join(tmpdir, 'upload.zip')
        with open(zip_path, 'wb') as fh:
            fh.write(blob)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            if not names:
                raise ValueError('备份文件是空的')
            for name in names:
                norm = name.replace('\\', '/')
                if os.path.isabs(norm) or '..' in norm.split('/'):
                    raise ValueError('备份文件包含不安全路径')
                if norm != 'ledger.db' and not (norm.startswith('covers/') and '/' not in norm[7:]):
                    raise ValueError('备份文件包含不支持的条目')
            zf.extractall(tmpdir)
        db_file = os.path.join(tmpdir, 'ledger.db')
        if not os.path.isfile(db_file):
            raise ValueError('备份文件缺少 ledger.db')
        check = sqlite3.connect(db_file)
        try:
            if check.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('数据库完整性校验失败')
            tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {'transactions', 'accounts', 'transfers'}.issubset(tables):
                raise ValueError('备份数据库缺少必要数据表')
        finally:
            check.close()
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        safety = f'{DB_PATH}.bak-restore-{stamp}'
        if os.path.isfile(DB_PATH):
            shutil.copy2(DB_PATH, safety)
        else:
            safety = ''
        os.replace(db_file, DB_PATH)
        covers_tmp = os.path.join(tmpdir, 'covers')
        if os.path.isdir(covers_tmp):
            os.makedirs(COVER_DIR, exist_ok=True)
            for name in os.listdir(covers_tmp):
                src = os.path.join(covers_tmp, name)
                if os.path.isfile(src) and os.path.basename(name) == name:
                    shutil.copy2(src, os.path.join(COVER_DIR, name))
        return safety
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def report_context(conn, month=None, day=None):
    p = period_from_day(day) if day else period_from_month(month)
    ctx = stats_payload(conn, p)
    ctx['top_expense_days'] = [dict(r) for r in conn.execute(
        "SELECT tx_date,ROUND(SUM(amount),2) amount FROM transactions "
        "WHERE kind='expense' AND tx_date LIKE ? GROUP BY tx_date ORDER BY amount DESC LIMIT 3",
        (p['key'] + '%',)).fetchall()]
    return ctx


# ---------------- 共享事实包（fact pack） ----------------
# 报表与管家必须引用同一份事实：既包含聚合值，也包含逐笔交易与备注。
# 模型只负责解释，不允许重新计算或推测数字。

FACT_TX_LIMIT = 400


def _account_label(row):
    if row.get('bank') or row.get('card_name'):
        return f"{row.get('bank') or ''} · {row.get('card_name') or ''}".strip(' ·')
    return row.get('account') or '未指定账户'


def build_fact_pack(conn, month=None, day=None):
    """把一次分析所需的事实一次性序列化，报表与管家共用。"""
    ctx = report_context(conn, month, day)
    key = ctx['key']
    rows = [dict(r) for r in conn.execute(
        'SELECT t.id,t.tx_date,t.kind,t.amount,t.category,t.note,t.mood,t.impulse,t.account_id,'
        'a.bank,a.card_name,a.card_type,a.channel FROM transactions t '
        'LEFT JOIN accounts a ON a.id=t.account_id '
        'WHERE t.tx_date LIKE ? ORDER BY t.tx_date, t.id', (key + '%',)).fetchall()]

    transactions, notes = [], []
    for r in rows:
        item = {
            'id': r['id'], 'date': r['tx_date'], 'kind': r['kind'],
            'amount': round(float(r['amount']), 2), 'category': r['category'],
            'note': (r['note'] or '').strip(), 'mood': r['mood'] or '',
            'impulse': int(r['impulse'] or 0), 'account': _account_label(r),
        }
        mood = MOOD_MAP.get(item['mood'])
        item['mood_label'] = mood['label'] if mood else ''
        transactions.append(item)
        if item['note']:
            notes.append({'id': item['id'], 'date': item['date'], 'amount': item['amount'],
                          'category': item['category'], 'note': item['note']})

    total_expense = ctx['expense'] or 0.0
    expense_cats = [c for c in ctx['categories'] if c['kind'] == 'expense']
    for c in ctx['categories']:
        base = ctx['income'] if c['kind'] == 'income' else total_expense
        c['share'] = round(float(c['amount']) / base * 100, 1) if base else 0.0

    limit_cards = [a for a in ctx['accounts'] if float(a['monthly_limit']) > 0]
    over_cards = [a for a in limit_cards if a['month_over']]
    impulse_rows = [t for t in transactions if t['impulse']]
    impulse_amount = round(sum(t['amount'] for t in impulse_rows), 2)
    expense_rows = [t for t in transactions if t['kind'] == 'expense']
    biggest = max(expense_rows, key=lambda t: t['amount']) if expense_rows else None
    biggest_day = ctx['top_expense_days'][0] if ctx['top_expense_days'] else None
    income_rows = [t for t in transactions if t['kind'] == 'income']
    no_note = len([t for t in transactions if not t['note']])
    savings_rate = round((ctx['balance'] / ctx['income'] * 100), 1) if ctx['income'] else 0.0

    ctx['transactions'] = transactions[:FACT_TX_LIMIT]
    ctx['transactions_truncated'] = max(0, len(transactions) - FACT_TX_LIMIT)
    ctx['notes'] = notes
    ctx['impulse_transactions'] = impulse_rows[:20]
    ctx['savings_rate'] = savings_rate
    ctx['coverage'] = {
        'transactions_total': len(transactions), 'transactions_used': len(ctx['transactions']),
        'expense_count': len(expense_rows), 'income_count': len(income_rows),
        'notes_total': len(notes), 'transactions_without_note': no_note,
        'accounts_total': len(ctx['accounts']), 'limit_cards': len(limit_cards),
        'days_with_expense': len([d for d in ctx['daily'] if d['expense']]),
        'truncated': ctx['transactions_truncated'],
    }
    ctx['anomalies'] = {
        'over_limit_accounts': [{'name': _account_label(a), 'limit': a['monthly_limit'],
                                 'used': a['month_used'],
                                 'percent': round(a['month_used'] / a['monthly_limit'] * 100, 1)}
                                for a in over_cards],
        'near_limit_accounts': [{'name': _account_label(a), 'percent': a['month_percent']}
                                for a in limit_cards if 80 <= (a['month_percent'] or 0) <= 100],
        'impulse_count': len(impulse_rows), 'impulse_amount': impulse_amount,
        'impulse_percent': round(impulse_amount / total_expense * 100, 1) if total_expense else 0.0,
        'biggest_expense': biggest and {'date': biggest['date'], 'amount': biggest['amount'],
                                        'category': biggest['category'], 'note': biggest['note'],
                                        'account': biggest['account']},
        'biggest_day': biggest_day,
        'savings_rate': savings_rate,
        'zero_expense': total_expense == 0,
        'note_rate': round(len(notes) / len(transactions) * 100, 1) if transactions else 0.0,
    }
    ctx['facts'] = collect_fact_numbers(ctx)
    return ctx


def collect_fact_numbers(ctx):
    """把事实包里所有「允许出现在输出中的数字」收集成可对账的集合。"""
    amounts, percents, counts = set(), set(), set()

    def money(v):
        try:
            amounts.add(round(float(v), 2))
        except (TypeError, ValueError):
            pass

    def pct(v):
        try:
            percents.add(round(float(v), 1))
        except (TypeError, ValueError):
            pass

    def cnt(v):
        try:
            counts.add(int(v))
        except (TypeError, ValueError):
            pass

    for key in ('income', 'expense', 'balance', 'assets', 'liabilities', 'net_assets'):
        money(ctx.get(key, 0))
    cur, prev = ctx['current'], ctx['previous']
    for key in ('income', 'expense', 'balance'):
        money(cur.get(key, 0)); money(prev.get(key, 0))
    money(abs(cur['expense'] - prev['expense']))
    money(abs(cur['income'] - prev['income']))
    cnt(ctx['count']); cnt(cur['count']); cnt(prev['count'])
    pct(ctx['savings_rate'])

    for c in ctx['categories']:
        money(c['amount']); pct(c.get('share'))
    for a in ctx['accounts']:
        money(a['balance']); money(a['credit_used']); money(a['monthly_limit'])
        money(a['month_used']); money(a['month_remaining'] if a['month_remaining'] is not None else 0)
        if a['month_percent'] is not None:
            pct(a['month_percent'])
        money(abs(float(a['monthly_limit']) - float(a['month_used'])))
    for d in ctx['daily']:
        money(d['income']); money(d['expense'])
    for d in ctx.get('top_expense_days', []):
        money(d['amount'])
    for t in ctx['transactions']:
        money(t['amount'])
    for n in ctx['notes']:
        money(n['amount'])

    cov = ctx['coverage']
    for key in ('transactions_total', 'expense_count', 'income_count', 'notes_total',
                'accounts_total', 'limit_cards', 'days_with_expense', 'transactions_without_note'):
        cnt(cov[key])
    ano = ctx['anomalies']
    money(ano['impulse_amount']); pct(ano['impulse_percent']); cnt(ano['impulse_count'])
    pct(ano['note_rate'])
    if ano['biggest_expense']:
        money(ano['biggest_expense']['amount'])
    return {'amounts': sorted(amounts), 'percents': sorted(percents), 'counts': sorted(counts)}


def _fact_tx_line(t):
    parts = [f"[{t['id']}]", t['date'], '收入' if t['kind'] == 'income' else '支出',
             t['category'], f"{t['amount']:.2f} 元", t['account']]
    if t['note']:
        parts.append(f"备注「{t['note']}」")
    if t.get('mood_label'):
        parts.append(f"心情{t['mood_label']}")
    if t['impulse']:
        parts.append('标记冲动消费')
    return ' | '.join(parts)


def _fact_coverage_line(ctx):
    cov = ctx.get('coverage') or {}
    if not cov:
        return '数据覆盖：下表就是本次分析可用的全部事实，没有列出的内容不得推断。'
    extra = f"，另有 {cov['truncated']} 笔因长度限制未逐笔列出" if cov['truncated'] else ''
    return (f"数据覆盖：{ctx['label']} 共 {cov['transactions_total']} 笔账单"
            f"（支出 {cov['expense_count']} 笔、收入 {cov['income_count']} 笔）{extra}，"
            f"备注 {cov['notes_total']} 条，账户 {cov['accounts_total']} 个，"
            f"有支出的日期 {cov['days_with_expense']} 天。这就是全部可用事实，没有列出的内容不得推断。")


def _fact_common_lines(ctx):
    """总额、分类、账户、逐笔明细、备注、已核实事实：报表与管家共用同一份事实。"""
    cur, prev = ctx['current'], ctx['previous']
    cov = ctx.get('coverage') or {}
    savings_rate = ctx.get('savings_rate')
    if savings_rate is None:
        savings_rate = (cur['balance'] / cur['income'] * 100) if cur['income'] else 0.0
    lines = [
        _fact_coverage_line(ctx),
        f"【总额】收入 {cur['income']:.2f} 元；支出 {cur['expense']:.2f} 元；结余 {cur['balance']:.2f} 元；"
        f"记账 {cur['count']} 笔",
        f"【上期对比】{ctx['previous_label']} 收入 {prev['income']:.2f} 元；支出 {prev['expense']:.2f} 元；"
        f"结余 {prev['balance']:.2f} 元",
        f"【资产负债】账户总资产 {ctx['assets']:.2f} 元；信用卡欠款 {ctx['liabilities']:.2f} 元；"
        f"净资产 {ctx['net_assets']:.2f} 元",
        f"【结余率】{savings_rate:.1f}%（结余 ÷ 收入，不是支出占比）",
        '',
        '【支出分类】按金额降序，含占支出比例：',
    ]
    expense_cats = [c for c in ctx['categories'] if c['kind'] == 'expense']
    if expense_cats:
        for c in expense_cats:
            share = c.get('share')
            if share is None:
                share = c['amount'] / (cur['expense'] or 1) * 100
            lines.append(f"- {c['category']}：{c['amount']:.2f} 元，占支出 {share:.1f}%")
    else:
        lines.append('- 本期无支出记录')
    income_cats = [c for c in ctx['categories'] if c['kind'] == 'income']
    lines.append('【收入分类】')
    if income_cats:
        for c in income_cats:
            share = c.get('share')
            if share is None:
                share = c['amount'] / (cur['income'] or 1) * 100
            lines.append(f"- {c['category']}：{c['amount']:.2f} 元，占收入 {share:.1f}%")
    else:
        lines.append('- 本期无收入记录')
    if ctx.get('top_expense_days'):
        lines.append('【支出最高的日期】')
        for d in ctx['top_expense_days']:
            lines.append(f"- {d['tx_date']}：{d['amount']:.2f} 元")
    lines.append('')
    limit_cards = [a for a in ctx['accounts'] if float(a['monthly_limit']) > 0]
    if limit_cards:
        lines.append('【账户额度】“月限额”是当月最多可以花的上限，不是要花完的目标；'
                     '使用率 ≥ 90% 才算接近额度上限，超过 100% 才是“已超限”。')
        for a in limit_cards:
            used, limit = a['month_used'], a['monthly_limit']
            state = f"已超限 {used - limit:.2f} 元" if used > limit else f"剩余额度 {limit - used:.2f} 元"
            lines.append(f"- {a['bank']} · {a['card_name']}：月限额 {limit:.2f} 元，本月已用 {used:.2f} 元"
                         f"（{a['month_percent']:.1f}%），{state}")
    else:
        lines.append('【账户额度】所有账户均未设置月消费上限（不限额，不要讨论额度使用或超限）。')
    lines.append('【账户余额与欠款】')
    for a in ctx['accounts']:
        label = _account_label(a)
        if a['card_type'] == 'credit':
            lines.append(f"- {label}（信用卡）：已用 {a['credit_used']:.2f} 元，信用额度 {a['credit_limit']:.2f} 元")
        else:
            lines.append(f"- {label}（{CHANNEL_LABELS.get(a.get('channel') or 'bank', '银行卡')}）：余额 {a['balance']:.2f} 元")
    lines.append('')
    transactions = ctx.get('transactions') or []
    if transactions:
        total = cov.get('transactions_total', len(transactions))
        lines.append(f'【逐笔明细】本期全部 {total} 笔，格式：ID | 日期 | 类型 | 分类 | 金额 | 账户 | 备注 | 心情 | 标记')
        for t in transactions:
            lines.append('- ' + _fact_tx_line(t))
        if cov.get('truncated'):
            lines.append(f"- 另有 {cov['truncated']} 笔未逐笔列出，只计入上面的汇总")
        lines.append('')
        notes = ctx.get('notes') or []
        lines.append(f"【备注】本期共 {len(notes)} 条备注：")
        if notes:
            for n in notes:
                lines.append(f"- [{n['id']}] {n['date']} {n['category']} {n['amount']:.2f} 元：{n['note']}")
        else:
            lines.append('- 本期没有任何备注')
        lines.append('')
    ano = ctx.get('anomalies') or {}
    if ano:
        lines.append('【已核实的事实】以下判断只有在这里成立时才允许出现在报告中：')
        if ano['over_limit_accounts']:
            for a in ano['over_limit_accounts']:
                lines.append(f"- 已超限账户：{a['name']}，已用 {a['used']:.2f} / 限额 {a['limit']:.2f} 元（{a['percent']:.1f}%）")
        else:
            lines.append('- 本期没有任何账户超限；不要输出“超限”“超额”“额度不够”之类的判断')
        for a in ano['near_limit_accounts']:
            lines.append(f"- 接近限额（≥80%）：{a['name']}，使用率 {a['percent']:.1f}%")
        if ano['impulse_count']:
            lines.append(f"- 冲动消费 {ano['impulse_count']} 笔，合计 {ano['impulse_amount']:.2f} 元，占支出 {ano['impulse_percent']:.1f}%")
        else:
            lines.append('- 本期冲动消费为 0 元、0 笔；不要泛化指责“冲动消费”')
        if ano['biggest_expense']:
            b = ano['biggest_expense']
            lines.append(f"- 最大一笔支出：{b['date']} {b['category']} {b['amount']:.2f} 元（{b['account']}）")
        if ano['zero_expense']:
            lines.append('- 本期没有任何支出记录，不要编造支出结构')
        lines.append('')
    return lines


def build_day_report_prompt(ctx):
    lines = [
        '你是一名严谨、克制的个人财务分析师。请根据下面这份真实账本事实，撰写一份中文单日财务分析报告。',
        '',
        '写作要求：',
        '1. 只能引用下方【账本事实】里出现的数字和结论，禁止自行计算、换算或推测；写不出依据的判断就不要写。',
        '2. 必须严格使用这四个二级标题，标题文字不得改动：## 当日概览、## 收支结构、## 账户与额度、## 后续建议。',
        '3. 结论要具体：建议必须能对应到某笔账单、某条备注或某个账户。',
        '4. 不要输出 Markdown 表格，使用短段落和短列表，全文 300-450 字。',
        '5. 同一条建议只写一次，不要在不同小节重复表述。',
        '6. 后续建议只给方向性做法（如控制某类支出、关注某个账户），禁止设定具体花费目标或存款金额。',
        '7. 只有事实中确实存在“已超限”账户时才允许说“超限/超额”；冲动消费为 0 时不要评价冲动消费。',
        '',
        '【账本事实】',
        f"统计日期：{ctx['label']}",
    ]
    lines.extend(_fact_common_lines(ctx))
    lines.append('请直接输出报告正文，不要复述这些数据清单。')
    return '\n'.join(lines)


def build_report_prompt(ctx):
    if ctx.get('period') == 'day':
        return build_day_report_prompt(ctx)
    lines = [
        '你是一名严谨、克制的个人财务分析师。请根据下面这份真实账本事实，撰写一份中文月度财务分析报告。',
        '',
        '写作要求：',
        '1. 只能引用下方【账本事实】里出现的数字和结论，禁止自行计算、换算或推测；写不出依据的判断就不要写。',
        '2. 必须严格使用这四个二级标题，标题文字不得改动：## 本期概览、## 收支结构、## 账户与额度、## 下月建议。',
        '3. 结论要具体：建议必须能对应到某笔账单、某条备注或某个账户，不要写放之四海而皆准的空话。',
        '4. 不要输出 Markdown 表格，使用短段落和短列表，全文 350-500 字。',
        '5. 同一条建议只写一次，不要在不同小节重复表述。',
        '6. 下月建议只给方向性做法（如控制某类支出、关注某个账户），禁止设定具体花费目标或存款金额。',
        '7. 只有事实中确实存在“已超限”账户时才允许说“超限/超额”；冲动消费为 0 时不要评价冲动消费。',
        '',
        '【账本事实】',
        f"统计月份：{ctx['month']}",
    ]
    lines.extend(_fact_common_lines(ctx))
    lines.append('请直接输出报告正文，不要复述这些数据清单。')
    return '\n'.join(lines)


# ---------------- AI 输出事实校验 ----------------

MONEY_RE = re.compile(r'(?:¥|￥)\s*(-?\d[\d,]*(?:\.\d+)?)|(-?\d[\d,]*(?:\.\d+)?)\s*(?:元|块钱|块)')
SMALL_MONEY_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(?:毛|角)')
# 「吃掉一块钱」这类中文数字同样是金额陈述，必须对账
CN_MONEY_RE = re.compile(r'([一两二三四五六七八九十])\s*(?:块|元)')
CN_NUM = {'一': 1, '两': 2, '二': 2, '三': 3, '四': 4, '五': 5,
          '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}
PERCENT_RE = re.compile(r'(\d+(?:\.\d+)?)\s*[%％]')

# 高风险结论：只有事实成立时才允许出现
RISK_RULES = [
    ('over_limit', ('超限', '超额', '超出额度', '额度不够'), '没有任何账户超过月限额'),
    ('moonlight', ('月光族', '月光', '入不敷出', '月月光'), '结余率并不低，不属于月光状态'),
    ('impulse', ('冲动消费',), '本期冲动消费为 0 元、0 笔'),
]


def _to_float(text):
    try:
        return round(float(text.replace(',', '')), 2)
    except (AttributeError, ValueError):
        return None


def _near(value, allowed, tolerance=0.01, floor=0.02):
    for a in allowed:
        if abs(value - a) <= max(floor, abs(a) * tolerance):
            return a
    return None


def collect_allowed_amounts(ctx):
    """允许出现在输出中的金额：事实包里的金额 + 可验证的分类合计。"""
    facts = ctx.get('facts') or collect_fact_numbers(ctx)
    allowed = list(facts['amounts'])
    cats = [float(c['amount']) for c in ctx['categories']]
    for i in range(len(cats)):
        for j in range(i + 1, len(cats)):
            allowed.append(round(cats[i] + cats[j], 2))
    return allowed


def audit_ai_output(text, ctx):
    """把输出里的数字与结论逐项对账。

    返回 {'ok': bool, 'issues': [...], 'warnings': [...], 'checked': n}
    issues 表示可被账本直接证伪的硬冲突（会触发重试 / 替换为确定性摘要）。
    """
    facts = ctx.get('facts') or collect_fact_numbers(ctx)
    allowed_amounts = collect_allowed_amounts(ctx)
    allowed_percents = facts['percents']
    issues, warnings = [], []
    checked = 0

    # 1) 金额：只允许引用事实包里存在的金额（或两个分类的合法合计）
    for m in MONEY_RE.finditer(text):
        raw = m.group(1) or m.group(2)
        value = _to_float(raw)
        if value is None:
            continue
        checked += 1
        if value == 0:
            continue
        if _near(value, allowed_amounts) is None:
            issues.append(f'金额「{raw} 元」在账本中找不到依据')
    for m in SMALL_MONEY_RE.finditer(text):
        value = round(float(m.group(1)) / 10, 2)
        checked += 1
        if value == 0:
            continue
        if _near(value, allowed_amounts) is None:
            issues.append(f'金额「{m.group(1)} 毛」在账本中找不到依据')
    for m in CN_MONEY_RE.finditer(text):
        value = float(CN_NUM[m.group(1)])
        checked += 1
        if _near(value, allowed_amounts) is None:
            issues.append(f'金额「{m.group(1)} 块钱」在账本中找不到依据')

    # 2) 比例：必须能由事实包里的金额算出来
    for m in PERCENT_RE.finditer(text):
        value = _to_float(m.group(1))
        if value is None:
            continue
        checked += 1
        if _near(value, allowed_percents) is None:
            warnings.append(f'比例「{m.group(1)}%」未在账本中直接出现')

    # 3) 语义槽位：结余 / 总资产 / 欠款这类唯一口径的数字必须精确
    slots = [
        ('结余率', 'percent', facts['percents'], facts['percents'], '结余率'),
        ('结余', 'money', float(ctx['current']['balance']), float(ctx['previous']['balance']), '结余'),
        ('净资产', 'money', float(ctx['net_assets']), None, '净资产'),
        ('总资产', 'money', float(ctx['assets']), None, '账户总资产'),
        ('信用卡欠款', 'money', float(ctx['liabilities']), None, '信用卡欠款'),
    ]
    prev_markers = ('上期', '上月', '上一', '去年', '上个月')
    for kw, kind, cur_value, prev_value, label in slots:
        start = text.find(kw)
        while start >= 0:
            if kind == 'percent' and text[start:start + 3] != '结余率':
                start = text.find(kw, start + 1)
                continue
            window = text[start:start + 26]
            line_start = max(text.rfind('\n', 0, start), text.rfind('。', 0, start))
            before = text[line_start + 1:start]
            is_prev = bool(prev_value is not None and (
                any(before.startswith(mk) for mk in prev_markers)
                or any(mk in before[:14] for mk in prev_markers)))
            expected = prev_value if is_prev else cur_value
            m = PERCENT_RE.search(window) if kind == 'percent' else MONEY_RE.search(window)
            if m:
                raw = m.group(1) if kind == 'percent' else (m.group(1) or m.group(2))
                value = _to_float(raw)
                checked += 1
                allowed = expected if isinstance(expected, list) else [expected]
                if value is not None and _near(value, allowed) is None:
                    suffix = '（上期）' if is_prev else ''
                    shown = f'{allowed[0]:.2f}' if len(allowed) == 1 else '账本中的比例'
                    issues.append(f'{label}{suffix}写成了 {raw}，账本中是 {shown}')
            start = text.find(kw, start + 1)

    # 4) 高风险结论：事实不成立时不允许出现
    ano = ctx.get('anomalies') or {}
    conditions = {
        'over_limit': bool(ano.get('over_limit_accounts')),
        'moonlight': (ctx.get('savings_rate') or 0) < 10,
        'impulse': bool(ano.get('impulse_count')),
    }
    for key, words, reason in RISK_RULES:
        if conditions.get(key):
            continue
        flagged = False
        for w in words:
            if flagged:
                break
            idx = text.find(w)
            # “没有超限”“冲动消费为 0”这类否定表述是允许的
            while idx >= 0:
                before = text[max(0, idx - 10):idx]
                negations = ('没有', '并没', '并未', '无', '未', '零', '0 ', '不是', '不算', '不属于')
                if not any(neg in before for neg in negations):
                    issues.append(f'出现「{w}」的判断，但{reason}')
                    flagged = True
                    break
                idx = text.find(w, idx + 1)

    # 去重，保留顺序
    seen = set()
    uniq = []
    for item in issues:
        if item not in seen:
            seen.add(item)
            uniq.append(item)
    return {'ok': not uniq, 'issues': uniq, 'warnings': warnings, 'checked': checked}


def deterministic_report_text(ctx):
    """校验失败时的兜底：全部数字直接来自事实包，保证可对账。"""
    cur, prev = ctx['current'], ctx['previous']
    is_day = ctx.get('period') == 'day'
    scope = '当日' if is_day else '本月'
    savings = ctx.get('savings_rate') or 0
    lines = ['## 当日概览' if is_day else '## 本期概览',
             f"{scope}收入 {cur['income']:.2f} 元，支出 {cur['expense']:.2f} 元，结余 {cur['balance']:.2f} 元，"
             f"共 {cur['count']} 笔账单" + (f"，结余率 {savings:.1f}%。" if cur['income'] else "。"),
             f"上一期（{ctx['previous_label']}）支出 {prev['expense']:.2f} 元，结余 {prev['balance']:.2f} 元。",
             '',
             '## 收支结构']
    expense_cats = [c for c in ctx['categories'] if c['kind'] == 'expense']
    if expense_cats:
        for c in expense_cats[:6]:
            share = c.get('share')
            if share is None:
                share = c['amount'] / (cur['expense'] or 1) * 100
            lines.append(f"- {c['category']}：{c['amount']:.2f} 元，占支出 {share:.1f}%")
    else:
        lines.append('- 本期没有支出记录。')
    notes = ctx.get('notes') or []
    cov = ctx.get('coverage') or {}
    if notes:
        lines.append(f"本期共有 {len(notes)} 条备注，记录了具体消费场景，例如："
                     f"「{notes[0]['note']}」（{notes[0]['amount']:.2f} 元，{notes[0]['category']}）。")
    lines.extend(['', '## 账户与额度' if is_day else '## 账户与额度'])
    limit_cards = [a for a in ctx['accounts'] if float(a['monthly_limit']) > 0]
    over = [a for a in limit_cards if a['month_over']]
    if limit_cards:
        if over:
            for a in over:
                lines.append(f"- {a['bank']} · {a['card_name']} 已超限：已用 {a['month_used']:.2f} / 月限额 {a['monthly_limit']:.2f} 元。")
        else:
            used_rate = max((a['month_percent'] or 0) for a in limit_cards)
            lines.append(f"设置月限额的 {len(limit_cards)} 个账户均未超限，最高使用率 {used_rate:.1f}%。")
    else:
        lines.append('所有账户都没有设置月消费上限。')
    lines.append(f"账户总资产 {ctx['assets']:.2f} 元，信用卡欠款 {ctx['liabilities']:.2f} 元，净资产 {ctx['net_assets']:.2f} 元。")
    lines.extend(['', '## 后续建议' if is_day else '## 下月建议'])
    if expense_cats:
        top = expense_cats[0]
        share = top.get('share') or (top['amount'] / (cur['expense'] or 1) * 100)
        lines.append(f"- {top['category']}占支出的 {share:.1f}%，是本期最大项，可优先从这里找节省空间。")
    if over:
        lines.append('- 已超限账户需要先恢复额度，再考虑新增消费。')
    elif limit_cards:
        lines.append('- 限额账户目前都在额度内，保持现有节奏即可。')
    else:
        lines.append('- 可以为常用账户设置月限额，让超支更早被发现。')
    if cov.get('transactions_without_note'):
        lines.append(f"- 本期有 {cov['transactions_without_note']} 笔账单没有备注，补上备注能让下次分析更具体。")

    return '\n'.join(lines)


def deterministic_roast_text(ctx):
    cur = ctx['current']
    expense_cats = [c for c in ctx['categories'] if c['kind'] == 'expense']
    ano = ctx.get('anomalies') or {}
    savings = ctx.get('savings_rate') or 0
    top = expense_cats[0] if expense_cats else None
    lines = ['## 管家开场',
             f"这个月一共 {cur['count']} 笔账单，收入 {cur['income']:.2f} 元、支出 {cur['expense']:.2f} 元，"
             f"结余 {cur['balance']:.2f} 元。先把数字摆清楚，再聊别的。",
             '', '## 本月审判']
    if top:
        share = top.get('share') or (top['amount'] / (cur['expense'] or 1) * 100)
        lines.append(f"{top['category']}是本月最大的一笔开销，{top['amount']:.2f} 元，占支出 {share:.1f}%。")
    else:
        lines.append('本月没有支出记录，账本安静得像放假。')
    if ano.get('impulse_count'):
        lines.append(f"冲动消费 {ano['impulse_count']} 笔、{ano['impulse_amount']:.2f} 元，标记得很诚实。")
    else:
        lines.append('本月没有标记冲动消费，这一点值得表扬。')
    if ano.get('over_limit_accounts'):
        lines.append('有账户已经超限，额度先补上再说。')
    lines.extend(['', '## 一句忠告',
                  f"结余率 {savings:.1f}%，保持这个节奏比任何理财鸡汤都实在。"])
    return '\n'.join(lines)


# ---------------- 云端模型配置 ----------------

AI_DEFAULTS = {
    'base_url': '',
    'model': '',
    'api_key': '',
    'temperature': 0.3,
    'timeout': 180.0,
}


class LLMError(Exception):
    pass


def mask_api_key(key):
    """掩码只暴露首尾各 4 位，中间用圆点占位；太短的密钥整体打码。"""
    key = str(key or '')
    if not key:
        return ''
    if len(key) <= 10:
        return '••••••'
    dots = '•' * max(6, min(12, len(key) - 8))
    return f"{key[:4]}{dots}{key[-4:]}"


def read_settings(conn):
    return {r['key']: r['value'] for r in conn.execute('SELECT key, value FROM app_settings').fetchall()}


def write_setting(conn, key, value):
    conn.execute('INSERT INTO app_settings(key,value) VALUES(?,?) '
                 'ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, str(value)))


def load_ai_config(conn=None):
    """默认值 ← 环境变量 ← 数据库配置。返回可直接使用的云端模型配置。"""
    cfg = dict(AI_DEFAULTS)
    cfg['base_url'] = (os.environ.get('AI_BASE_URL') or '').strip().rstrip('/')
    cfg['model'] = (os.environ.get('AI_MODEL') or '').strip()
    if os.environ.get('AI_API_KEY'):
        cfg['api_key'] = os.environ['AI_API_KEY']
    try:
        cfg['timeout'] = float(os.environ.get('AI_TIMEOUT') or cfg['timeout'])
    except ValueError:
        pass

    own = conn is None
    conn = conn or connect()
    try:
        stored = read_settings(conn)
    except sqlite3.Error:
        stored = {}
    finally:
        if own:
            conn.close()
    for key, field in (('ai.base_url', 'base_url'), ('ai.model', 'model'), ('ai.api_key', 'api_key')):
        if stored.get(key):
            cfg[field] = stored[key]
    for key, field in (('ai.temperature', 'temperature'), ('ai.timeout', 'timeout')):
        if stored.get(key):
            try:
                cfg[field] = float(stored[key])
            except ValueError:
                pass
    cfg['base_url'] = str(cfg['base_url']).strip().rstrip('/')
    cfg['model'] = str(cfg['model']).strip()
    cfg['provider'] = 'openai'
    cfg['configured'] = bool(stored.get('ai.model'))
    return cfg


def validate_ai_payload(data, existing=None):
    ex = existing or {}

    def pick(key, default):
        return data[key] if key in data and data[key] is not None else default

    provider = str(pick('provider', 'openai')).strip().lower()
    if provider not in ('', 'openai'):
        raise ValueError('只支持云端 OpenAI 兼容接口')
    base_url = str(pick('base_url', ex.get('base_url', ''))).strip().rstrip('/')
    if not base_url:
        raise ValueError('请填写云端服务地址，例如 https://api.deepseek.com/v1')
    parsed = urlsplit(base_url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError('服务地址需要是完整的 http(s) 地址，例如 https://api.deepseek.com/v1')
    model = str(pick('model', ex.get('model', ''))).strip()
    if not model:
        raise ValueError('模型名称不能为空')
    if len(model) > 120:
        raise ValueError('模型名称过长')
    api_key = str(pick('api_key', ex.get('api_key', '')) or '').strip()
    clearing = bool(data.get('clear_key'))
    if api_key == '' and clearing:
        api_key = ''
    elif api_key == '' and ex.get('api_key'):
        api_key = ex['api_key']  # 未填写表示保持原密钥
    if not api_key and not clearing:
        raise ValueError('使用云端模型需要填写 API Key')
    if len(api_key) > 400:
        raise ValueError('API Key 过长')
    try:
        temperature = round(float(pick('temperature', ex.get('temperature', 0.3))), 2)
    except (TypeError, ValueError):
        raise ValueError('温度需要是数字')
    if not 0 <= temperature <= 2:
        raise ValueError('温度需要在 0 - 2 之间')
    try:
        timeout = float(pick('timeout', ex.get('timeout', 180)))
    except (TypeError, ValueError):
        raise ValueError('超时时间需要是数字')
    if not 5 <= timeout <= 600:
        raise ValueError('超时时间需要在 5 - 600 秒之间')
    return dict(provider='openai', base_url=base_url, model=model, api_key=api_key,
                temperature=temperature, timeout=timeout)


def openai_root(base_url):
    base = str(base_url).rstrip('/')
    return base if base.endswith('/v1') else base + '/v1'


def llm_request(prompt, cfg, stream=True, temperature=None, num_predict=900):
    """统一的生成入口：返回迭代器（stream=True）或完整文本（stream=False）。"""
    if not cfg.get('base_url') or not cfg.get('model') or not cfg.get('api_key'):
        raise LLMError('还没有配置云端模型，请到设置页填写服务地址、模型名和 API Key。')
    timeout = float(cfg.get('timeout') or 180)
    temp = cfg.get('temperature', 0.3) if temperature is None else temperature

    url = openai_root(cfg['base_url']) + '/chat/completions'
    body = json.dumps({
        'model': cfg['model'],
        'messages': [{'role': 'user', 'content': prompt}],
        'temperature': temp,
        'max_tokens': num_predict,
        'stream': stream,
    }).encode('utf-8')
    headers = {'Content-Type': 'application/json',
               'Authorization': f"Bearer {cfg.get('api_key') or ''}"}

    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        detail = ''
        try:
            detail = e.read().decode('utf-8', 'ignore')[:300]
        except Exception:
            pass
        if e.code in (401, 403):
            raise LLMError(f'模型鉴权失败（{e.code}），请检查 API Key。{detail}'.strip())
        if e.code == 404:
            raise LLMError(f'模型或接口不存在（404）：{cfg["model"]}，请检查服务地址与模型名。{detail}'.strip())
        raise LLMError(f'模型服务返回错误 {e.code}。{detail}'.strip())
    except urllib.error.URLError as e:
        raise LLMError(f'无法连接模型服务（{cfg["base_url"]}）：{str(e.reason).rstrip("。")}')
    return resp


def llm_stream_text(prompt, cfg, temperature=None, num_predict=900):
    """逐段产出模型输出文本；失败抛 LLMError。"""
    resp = llm_request(prompt, cfg, stream=True, temperature=temperature, num_predict=num_predict)
    with resp:
        for raw in resp:
            line = raw.decode('utf-8', 'ignore').strip()
            if not line:
                continue
            if line.startswith('data:'):
                line = line[5:].strip()
            if line == '[DONE]':
                break
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get('error'):
                raise LLMError(str(obj['error']))
            for choice in obj.get('choices', []):
                text = (choice.get('delta') or {}).get('content')
                if text:
                    yield text


def llm_complete_text(prompt, cfg, temperature=None, num_predict=900):
    """非流式生成，用于校验失败后的定向重试。"""
    resp = llm_request(prompt, cfg, stream=False, temperature=temperature, num_predict=num_predict)
    with resp:
        raw = resp.read().decode('utf-8', 'ignore')
    try:
        obj = json.loads(raw or '{}')
    except json.JSONDecodeError:
        raise LLMError('模型返回了无法解析的内容')
    if obj.get('error'):
        raise LLMError(str(obj['error']))
    choices = obj.get('choices') or []
    if not choices:
        raise LLMError('模型没有返回内容')
    return ((choices[0].get('message') or {}).get('content') or '').strip()


def test_ai_connection(cfg):
    """连接测试：返回可用模型、延迟与错误类型，便于区分地址 / 密钥 / 模型问题。"""
    started = time.time()
    if not cfg.get('base_url'):
        return {'ok': False, 'kind': 'input', 'message': '还没有填写服务地址'}
    url = openai_root(cfg['base_url']) + '/models'
    headers = {'Accept': 'application/json',
               'Authorization': f"Bearer {cfg.get('api_key') or ''}"}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=min(float(cfg.get('timeout') or 10), 10)) as resp:
            data = json.loads(resp.read().decode('utf-8') or '{}')
        latency = int((time.time() - started) * 1000)
        models = [m.get('id', '') for m in data.get('data', [])][:50]
        ready = any(m == cfg['model'] or m.split(':')[0] == cfg['model'] for m in models) if models else True
        return {'ok': True, 'latency_ms': latency, 'models': models, 'model_ready': ready,
                'message': f'连接成功，延迟 {latency} ms' + ('' if ready else f'；未在列表中找到 {cfg["model"]}')}
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {'ok': False, 'kind': 'auth', 'message': f'鉴权失败（{e.code}），请检查 API Key'}
        if e.code == 404:
            return {'ok': False, 'kind': 'endpoint', 'message': f'接口路径不存在（404）：{url}'}
        return {'ok': False, 'kind': 'http', 'message': f'服务返回错误 {e.code}'}
    except urllib.error.URLError as e:
        return {'ok': False, 'kind': 'network',
                'message': f'无法连接（{cfg["base_url"]}）：{str(e.reason).rstrip("。")}'}
    except Exception as e:
        return {'ok': False, 'kind': 'unknown', 'message': f'测试失败：{e}'}


def config_public(cfg):
    return {
        'provider': 'openai',
        'provider_label': '云端模型',
        'base_url': cfg.get('base_url', ''),
        'model': cfg.get('model', ''),
        'temperature': cfg.get('temperature', 0.3),
        'timeout': cfg.get('timeout', 180),
        'has_key': bool(cfg.get('api_key')),
        'api_key_masked': mask_api_key(cfg.get('api_key')),
        'source': 'database' if cfg.get('configured') else 'environment',
    }


def sse(event, payload):
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def safe_next(target):
    """只允许跳回站内路径，避免登录后被利用做开放重定向。"""
    target = str(target or '').strip()
    if not target or not target.startswith('/') or target.startswith('//') or '\\' in target:
        return '/'
    if target == '/login' or target.startswith('/login?'):
        return '/'
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc:
        return '/'
    return target


def password_matches(value):
    return hmac.compare_digest(str(value or ''), str(ACCESS_PASSWORD))


@app.before_request
def require_unlock():
    if request.endpoint == 'static':
        # CSS / JS 需要公开给登录页；用户上传的封面图仍要求已解锁
        if request.path.startswith('/static/uploads/') and not is_unlocked():
            return jsonify(error='请先输入访问密码', auth_required=True), 401
        return None
    if request.endpoint in ('login', 'api_login'):
        return None
    if is_unlocked():
        return None
    if request.path.startswith('/api/'):
        return jsonify(error='请先输入访问密码', auth_required=True), 401
    target = request.full_path if request.query_string else request.path
    return redirect(url_for('login', next=target))


@app.after_request
def security_headers(response):
    # 锁定后不要用浏览器「后退」看到缓存的账本页面
    if request.endpoint != 'static':
        response.headers['Cache-Control'] = 'no-store'
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    return response


@app.route('/login', methods=['GET', 'POST'])
def login():
    target = safe_next(request.values.get('next'))
    if request.method == 'POST':
        if password_matches(request.form.get('password')):
            session.clear()
            session.permanent = True
            session['auth_token'] = AUTH_TOKEN
            return redirect(target)
        return render_template('login.html', error='密码不正确，请重试', next=target), 401
    if is_unlocked():
        return redirect(target)
    return render_template('login.html', error='', next=target)


@app.post('/api/login')
def api_login():
    data = request.get_json(silent=True) or request.form
    if not password_matches(data.get('password')):
        return jsonify(error='密码不正确'), 401
    session.clear()
    session.permanent = True
    session['auth_token'] = AUTH_TOKEN
    return jsonify(ok=True, next=safe_next(data.get('next')))


@app.post('/api/lock')
def lock_site():
    # 轮换服务端令牌：即使有人保存了旧 Cookie，也无法继续访问（含浏览器后退）。
    rotate_auth_token()
    session.clear()
    return jsonify(ok=True)


@app.route('/')
def dashboard(): return render_template('dashboard.html')
@app.route('/accounts')
def accounts_page(): return render_template('accounts.html')
@app.route('/transactions')
def transactions_page(): return render_template('transactions.html')
@app.route('/transfers')
def transfers_page(): return render_template('transfers.html')
@app.route('/analytics')
def analytics_page(): return render_template('analytics.html')
@app.route('/lab')
def lab_page(): return render_template('lab.html')

@app.get('/api/meta')
def meta():
    conn = connect()
    try:
        accounts = all_accounts(conn, True)
        categories = category_rows(conn)
    finally:
        conn.close()
    names = [c['name'] for c in categories]
    return jsonify(categories=categories,
                   expense_categories=names, income_categories=names,
                   accounts=accounts, moods=MOODS,
                   channels=[{'value': k, 'label': v} for k, v in CHANNEL_LABELS.items()])


@app.get('/api/categories')
def get_categories():
    conn = connect()
    try:
        return jsonify(items=category_payload(conn))
    finally:
        conn.close()


def clean_category_name(value):
    name = str(value or '').strip()
    if not name:
        raise ValueError('分类名称不能为空')
    if len(name) > 24:
        raise ValueError('分类名称最多 24 个字')
    if name in ('/', '-'):
        raise ValueError('分类名称不正确')
    return name


@app.post('/api/categories')
def create_category():
    d = request.get_json(silent=True) or {}
    conn = connect()
    try:
        name = clean_category_name(d.get('name'))
        if conn.execute('SELECT 1 FROM categories WHERE name=?', (name,)).fetchone():
            raise ValueError('该分类已存在')
        order = conn.execute('SELECT COALESCE(MAX(sort_order),0)+1 FROM categories').fetchone()[0]
        cur = conn.execute('INSERT INTO categories(name, sort_order) VALUES(?,?)', (name, order))
        conn.commit()
        return jsonify(ok=True, id=cur.lastrowid, item={'id': cur.lastrowid, 'name': name, 'sort_order': order})
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.put('/api/categories/<int:cid>')
def update_category(cid):
    d = request.get_json(silent=True) or {}
    conn = connect()
    try:
        row = conn.execute('SELECT * FROM categories WHERE id=?', (cid,)).fetchone()
        if not row:
            raise ValueError('分类不存在')
        name = clean_category_name(d.get('name'))
        dup = conn.execute('SELECT 1 FROM categories WHERE name=? AND id<>?', (name, cid)).fetchone()
        if dup:
            raise ValueError('该分类已存在')
        old = row['name']
        if name != old:
            conn.execute('UPDATE categories SET name=? WHERE id=?', (name, cid))
            # 账单、冷静室、挑战里存的是分类名称，改名时一起同步，历史统计不断档
            conn.execute('UPDATE transactions SET category=? WHERE category=?', (name, old))
            conn.execute('UPDATE cooling_items SET category=? WHERE category=?', (name, old))
            conn.execute('UPDATE spending_challenges SET category=? WHERE category=?', (name, old))
        conn.commit()
        return jsonify(ok=True, id=cid, item={'id': cid, 'name': name})
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.delete('/api/categories/<int:cid>')
def delete_category(cid):
    conn = connect()
    try:
        row = conn.execute('SELECT * FROM categories WHERE id=?', (cid,)).fetchone()
        if not row:
            raise ValueError('分类不存在')
        name = row['name']
        tx_count = conn.execute('SELECT COUNT(*) FROM transactions WHERE category=?', (name,)).fetchone()[0]
        account_count = conn.execute('SELECT COUNT(*) FROM accounts WHERE category_id=?', (cid,)).fetchone()[0]
        cooling_count = conn.execute('SELECT COUNT(*) FROM cooling_items WHERE category=?', (name,)).fetchone()[0]
        challenge_count = conn.execute('SELECT COUNT(*) FROM spending_challenges WHERE category=?', (name,)).fetchone()[0]
        if tx_count or account_count or cooling_count or challenge_count:
            parts = []
            if tx_count: parts.append(f'{tx_count} 笔账单')
            if account_count: parts.append(f'{account_count} 个关联账户')
            if cooling_count: parts.append(f'{cooling_count} 个冷静室项目')
            if challenge_count: parts.append(f'{challenge_count} 个挑战')
            raise ValueError(f'该分类仍被 {"、".join(parts)} 使用，不能删除；可以改名，或先调整这些内容')
        conn.execute('DELETE FROM categories WHERE id=?', (cid,))
        conn.commit()
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.get('/api/accounts')
def get_accounts():
    try:
        month = normalize_month(request.args.get('month'))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    conn = connect()
    try:
        rows = decorate_accounts(all_accounts(conn), month_usage(conn, month), month)
    finally:
        conn.close()
    return jsonify(rows)

@app.post('/api/accounts')
def create_account():
    d = request.get_json(silent=True) or {}
    conn = connect()
    try:
        p = parse_account_payload(d, conn=conn)
        cur = conn.execute(
            'INSERT INTO accounts(bank,card_name,card_number,card_type,debit_class,purpose,balance,balance_mode,'
            'credit_limit,credit_used,active,channel,channel_account,monthly_limit,category_id,sort_order) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,(SELECT COALESCE(MAX(sort_order),0)+1 FROM accounts))',
            (p['bank'], p['card_name'], p['card_number'], p['card_type'], p['debit_class'], p['purpose'],
             p['balance'], p['balance_mode'], p['credit_limit'], p['credit_used'], p['active'],
             p['channel'], p['channel_account'], p['monthly_limit'], p['category_id']))
        conn.commit()
        return jsonify(ok=True, id=cur.lastrowid, active=p['active'])
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.put('/api/accounts/<int:aid>')
def update_account(aid):
    d = request.get_json(silent=True) or {}
    conn = connect()
    try:
        a = conn.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
        if not a:
            raise ValueError('账户不存在')
        p = parse_account_payload(d, dict(a), conn=conn)
        conn.execute(
            'UPDATE accounts SET bank=?,card_name=?,card_number=?,card_type=?,debit_class=?,purpose=?,balance=?,'
            'balance_mode=?,credit_limit=?,credit_used=?,active=?,channel=?,channel_account=?,monthly_limit=?,'
            'category_id=? WHERE id=?',
            (p['bank'], p['card_name'], p['card_number'], p['card_type'], p['debit_class'], p['purpose'],
             p['balance'], p['balance_mode'], p['credit_limit'], p['credit_used'], p['active'],
             p['channel'], p['channel_account'], p['monthly_limit'], p['category_id'], aid))
        conn.commit()
        return jsonify(ok=True, id=aid, active=p['active'])
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.post('/api/accounts/reorder')
def reorder_accounts():
    d = request.get_json(silent=True) or {}
    ids = d.get('ids')
    if not isinstance(ids, list) or not ids:
        return jsonify(error='请提供账户顺序'), 400
    conn = connect()
    try:
        clean = []
        for value in ids:
            try:
                clean.append(int(value))
            except (TypeError, ValueError):
                raise ValueError('账户顺序不正确')
        if len(set(clean)) != len(clean):
            raise ValueError('账户顺序中有重复项')
        existing = {r['id'] for r in conn.execute('SELECT id FROM accounts').fetchall()}
        missing = set(clean) - existing
        if missing:
            raise ValueError('账户不存在')
        for idx, aid in enumerate(clean, 1):
            conn.execute('UPDATE accounts SET sort_order=? WHERE id=?', (idx, aid))
        conn.commit()
        return jsonify(ok=True, count=len(clean))
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.get('/api/group-order')
def get_group_order():
    conn = connect()
    try:
        rows = conn.execute('SELECT name FROM group_order ORDER BY sort_order, name').fetchall()
        return jsonify(order=[r['name'] for r in rows])
    finally:
        conn.close()


@app.post('/api/group-order')
def save_group_order():
    d = request.get_json(silent=True) or {}
    names = d.get('names')
    if not isinstance(names, list):
        return jsonify(error='请提供机构顺序'), 400
    conn = connect()
    try:
        clean = []
        for value in names:
            name = str(value or '').strip()
            if not name:
                raise ValueError('机构名称不能为空')
            if len(name) > 64:
                raise ValueError('机构名称过长')
            clean.append(name)
        if len(set(clean)) != len(clean):
            raise ValueError('机构顺序中有重复项')
        conn.execute('DELETE FROM group_order')
        for idx, name in enumerate(clean, 1):
            conn.execute('INSERT INTO group_order(name, sort_order) VALUES(?,?)', (name, idx))
        conn.commit()
        return jsonify(ok=True, count=len(clean))
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.delete('/api/accounts/<int:aid>')
def delete_account(aid):
    conn = connect()
    try:
        a = conn.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
        if not a:
            raise ValueError('账户不存在')
        linked = conn.execute('SELECT COUNT(*) FROM transactions WHERE account_id=?', (aid,)).fetchone()[0]
        linked_transfers = conn.execute('SELECT COUNT(*) FROM transfers WHERE from_account_id=? OR to_account_id=?', (aid, aid)).fetchone()[0]
        linked_cooling = conn.execute(
            "SELECT COUNT(*) FROM cooling_items WHERE account_id=? AND status='cooling'", (aid,)).fetchone()[0]
        if linked or linked_transfers or linked_cooling:
            raise ValueError('此账户已有账单、转账或冷静室项目，请改为停用账户，避免历史数据失去关联')
        conn.execute('DELETE FROM accounts WHERE id=?', (aid,))
        conn.commit()
        remove_cover_file(a['cover_image'])
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.post('/api/accounts/<int:aid>/cover')
def upload_cover(aid):
    conn = connect()
    try:
        a = conn.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
        if not a:
            raise ValueError('账户不存在')
        file = request.files.get('file')
        if not file or not file.filename:
            raise ValueError('请选择要上传的图片')
        ext = os.path.splitext(file.filename)[1].lower().lstrip('.')
        if ext not in COVER_EXTS:
            raise ValueError('仅支持 JPG、PNG、WEBP、GIF 格式')
        blob = file.read(COVER_MAX_BYTES + 1)
        if len(blob) > COVER_MAX_BYTES:
            raise ValueError('图片不能超过 5MB')
        if not blob:
            raise ValueError('图片内容为空')
        filename = f'{uuid.uuid4().hex}.{ext}'
        with open(os.path.join(COVER_DIR, filename), 'wb') as fh:
            fh.write(blob)
        conn.execute('UPDATE accounts SET cover_image=? WHERE id=?', (filename, aid))
        conn.commit()
        remove_cover_file(a['cover_image'])
        return jsonify(ok=True, cover_url=f'/static/uploads/covers/{filename}')
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.delete('/api/accounts/<int:aid>/cover')
def delete_cover(aid):
    conn = connect()
    try:
        a = conn.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
        if not a:
            raise ValueError('账户不存在')
        conn.execute("UPDATE accounts SET cover_image='' WHERE id=?", (aid,))
        conn.commit()
        remove_cover_file(a['cover_image'])
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.post('/api/accounts/<int:aid>/adjust')
def adjust_account(aid):
    d = request.get_json(force=True)
    conn = connect()
    try:
        a = conn.execute('SELECT * FROM accounts WHERE id=?', (aid,)).fetchone()
        if not a:
            raise ValueError('账户不存在')
        if a['card_type'] == 'credit':
            conn.execute('UPDATE accounts SET credit_used=? WHERE id=?', (max(0, float(d.get('credit_used', 0))), aid))
        else:
            conn.execute('UPDATE accounts SET balance=? WHERE id=?', (float(d.get('balance', 0)), aid))
        conn.commit()
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

PAGE_SIZES = (10, 20, 50, 100)
DEFAULT_PAGE_SIZE = 20


def normalize_page_args(args):
    """服务端分页参数：page ≥ 1，page_size 只允许 10/20/50/100，非法值回退 20。"""
    try:
        page = int(str(args.get('page') or 1))
    except (TypeError, ValueError):
        page = 1
    page = max(1, page)
    try:
        page_size = int(str(args.get('page_size') or DEFAULT_PAGE_SIZE))
    except (TypeError, ValueError):
        page_size = DEFAULT_PAGE_SIZE
    if page_size not in PAGE_SIZES:
        page_size = DEFAULT_PAGE_SIZE
    return page, page_size


def transaction_filters(args):
    where, params = [], []
    day_arg = args.get('day') or args.get('date')
    month_arg = args.get('month')
    if day_arg:
        where.append('tx_date=?'); params.append(normalize_day(day_arg))
    elif month_arg:
        where.append('tx_date LIKE ?'); params.append(normalize_month(month_arg) + '%')
    for key, col in [('kind', 'kind'), ('category', 'category')]:
        val = args.get(key)
        if val:
            where.append(f'{col}=?'); params.append(val)
    search = (args.get('search') or '').strip()
    if search:
        cols = ('note', 'category', 'counterparty', 'goods', 'payment_method',
                'status', 'trade_no', 'merchant_no', 'account')
        where.append('(' + ' OR '.join(f'{c} LIKE ?' for c in cols) + ')')
        params.extend([f'%{search}%'] * len(cols))
    return where, params


@app.get('/api/transactions')
def get_transactions():
    conn = connect()
    try:
        where, params = transaction_filters(request.args)
        clause = (' WHERE ' + ' AND '.join(where)) if where else ''
        total = conn.execute('SELECT COUNT(*) FROM transactions' + clause, params).fetchone()[0]
        page, page_size = normalize_page_args(request.args)
        pages = max(1, math.ceil(total / page_size)) if total else 0
        page = min(page, pages) if pages else 1
        offset = (page - 1) * page_size
        rows = with_created_at([dict(r) for r in conn.execute(
            'SELECT t.*,a.bank,a.card_name,a.card_type,a.channel FROM transactions t '
            'LEFT JOIN accounts a ON a.id=t.account_id' + clause +
            ' ORDER BY tx_date DESC,id DESC LIMIT ? OFFSET ?', params + [page_size, offset]).fetchall()])
        # 汇总按「筛选后的全部记录」算，不受分页影响，页脚与导出保持一致
        agg = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN kind='income' THEN amount END),0) income,"
            "COALESCE(SUM(CASE WHEN kind='expense' THEN amount END),0) expense "
            "FROM transactions" + clause, params).fetchone()
    except ValueError as e:
        return jsonify(error=str(e)), 400
    finally:
        conn.close()
    return jsonify(items=rows, total=total, page=page, page_size=page_size, pages=pages,
                   income=round(float(agg['income']), 2), expense=round(float(agg['expense']), 2))


@app.get('/api/transactions/all')
def get_transactions_all():
    """导出 / 打印场景需要全量数据时的显式入口，避免前端误以为默认接口不带分页。"""
    conn = connect()
    try:
        where, params = transaction_filters(request.args)
        sql = ('SELECT t.*,a.bank,a.card_name,a.card_type,a.channel FROM transactions t '
               'LEFT JOIN accounts a ON a.id=t.account_id')
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY tx_date DESC,id DESC'
        rows = with_created_at([dict(r) for r in conn.execute(sql, params).fetchall()])
    except ValueError as e:
        return jsonify(error=str(e)), 400
    finally:
        conn.close()
    return jsonify(items=rows, total=len(rows))

# ---------------- 微信 / 支付宝流水导入 ----------------
# 两份账单的列名不同但语义一致，解析时统一映射到同一组规范字段：
# 交易时间 tx_time / 交易对方 counterparty / 商品 goods / 收/支 kind /
# 金额 amount / 支付方式 payment_method / 交易状态 status /
# 交易单号 trade_no / 商户单号 merchant_no / 备注 note。

IMPORT_MAX_BYTES = 10 * 1024 * 1024
IMPORT_SOURCE_LABELS = {'wechat': '微信', 'alipay': '支付宝'}
PAYMENT_CARD_RE = re.compile(r'[（(]\s*(\d{4})\s*[)）]')

STATEMENT_FIELDS = {
    'tx_time': ('交易时间',),
    'counterparty': ('交易对方',),
    'goods': ('商品', '商品说明'),
    'direction': ('收/支',),
    'amount': ('金额(元)', '金额'),
    'payment_method': ('支付方式', '收/付款方式'),
    'status': ('当前状态', '交易状态'),
    'trade_no': ('交易单号', '交易订单号'),
    'merchant_no': ('商户单号', '商家订单号'),
    'note': ('备注',),
}
STATEMENT_REQUIRED = ('tx_time', 'direction', 'amount', 'payment_method', 'trade_no')


def _cell_text(value):
    if value is None:
        return ''
    if isinstance(value, str):
        return value.replace('\t', ' ').strip()
    return str(value).strip()


def _clean_slash(value):
    text = _cell_text(value)
    return '' if text in ('/', '-', '—', '--') else text


def _norm_header(value):
    text = _cell_text(value).replace('（', '(').replace('）', ')').replace(' ', '')
    return text


def _parse_statement_time(value):
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%d %H:%M:%S')
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day).strftime('%Y-%m-%d %H:%M:%S')
    text = _cell_text(value)
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y/%m/%d %H:%M:%S', '%Y-%m-%d %H:%M',
                '%Y/%m/%d %H:%M', '%Y-%m-%d', '%Y/%m/%d'):
        try:
            return datetime.strptime(text, fmt).strftime('%Y-%m-%d %H:%M:%S')
        except ValueError:
            continue
    raise ValueError(f'无法识别交易时间：{text or "（空）"}')


def _read_xlsx_table(blob):
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise ValueError('服务端缺少 openpyxl，暂时无法读取 .xlsx 账单')
    try:
        wb = load_workbook(io.BytesIO(blob), read_only=True, data_only=True)
    except Exception:
        raise ValueError('无法读取 Excel 文件，请确认上传的是微信或支付宝导出的原始账单')
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            for idx, row in enumerate(rows[:60]):
                headers = [_norm_header(c) for c in row]
                if '交易时间' in headers and any(h.startswith('金额') for h in headers):
                    return headers, rows[idx + 1:]
    finally:
        try:
            wb.close()
        except Exception:
            pass
    raise ValueError('无法识别账单格式：未在文件中找到“交易时间”表头')


def _read_csv_table(blob):
    text = None
    for enc in ('utf-8-sig', 'gb18030', 'gbk', 'utf-8'):
        try:
            text = blob.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError('无法识别 CSV 文件编码')
    rows = list(csv.reader(io.StringIO(text)))
    for idx, row in enumerate(rows[:60]):
        headers = [_norm_header(c) for c in row]
        if '交易时间' in headers and any(h.startswith('金额') for h in headers):
            return headers, rows[idx + 1:]
    raise ValueError('无法识别账单格式：未在文件中找到“交易时间”表头')


def parse_statement_file(filename, blob):
    """解析微信 / 支付宝账单，返回 (source, entries, stats)。"""
    if not blob:
        raise ValueError('账单文件为空')
    if len(blob) > IMPORT_MAX_BYTES:
        raise ValueError('账单文件不能超过 10MB')
    ext = os.path.splitext(str(filename or ''))[1].lower().lstrip('.')
    if ext == 'xlsx':
        headers, raw_rows = _read_xlsx_table(blob)
    elif ext == 'csv':
        headers, raw_rows = _read_csv_table(blob)
    elif ext == 'xls':
        raise ValueError('暂不支持旧版 .xls，请在 Excel 中另存为 .xlsx 或 .csv 后再上传')
    else:
        raise ValueError('仅支持 .xlsx 或 .csv 格式的微信 / 支付宝账单')

    index = {}
    for field, aliases in STATEMENT_FIELDS.items():
        for alias in aliases:
            if alias in headers:
                index[field] = headers.index(alias)
                break
    missing = [f for f in STATEMENT_REQUIRED if f not in index]
    if missing:
        raise ValueError('账单缺少必要列：' + '、'.join(missing))
    if '商品说明' in headers or '收/付款方式' in headers or '交易分类' in headers:
        source = 'alipay'
    elif '商品' in headers or '支付方式' in headers or '交易类型' in headers:
        source = 'wechat'
    elif '支付宝' in str(filename):
        source = 'alipay'
    else:
        source = 'wechat'

    entries = []
    skipped_neutral = skipped_zero = 0
    total = 0

    def cell(row, field):
        pos = index.get(field)
        if pos is None or pos >= len(row):
            return None
        return row[pos]

    for row_num, row in enumerate(raw_rows, 1):
        if row is None or all(_cell_text(c) == '' for c in row):
            continue
        total += 1
        try:
            tx_time = _parse_statement_time(cell(row, 'tx_time'))
        except ValueError as exc:
            raise ValueError(f'第 {row_num} 条记录：{exc}')
        direction = _cell_text(cell(row, 'direction'))
        amount_text = _cell_text(cell(row, 'amount')).replace('¥', '').replace(',', '').replace('元', '')
        try:
            amount = round(float(amount_text), 2)
        except (TypeError, ValueError):
            raise ValueError(f'第 {row_num} 条记录金额无法识别：{amount_text or "（空）"}')
        # 微信「/」与支付宝「不计收支」都不属于收入/支出，跳过；0 元优惠单同样跳过
        if direction not in ('支出', '收入'):
            skipped_neutral += 1
            continue
        if amount <= 0:
            skipped_zero += 1
            continue
        payment_method = _clean_slash(cell(row, 'payment_method'))
        status = _clean_slash(cell(row, 'status'))
        # 微信收款/红包入账时「支付方式」为 /，实际存入零钱，按零钱钱包归属
        if source == 'wechat' and not payment_method and '零钱' in status:
            payment_method = '零钱'
        entries.append({
            'tx_time': tx_time,
            'tx_date': tx_time[:10],
            'kind': 'expense' if direction == '支出' else 'income',
            'amount': amount,
            'counterparty': _clean_slash(cell(row, 'counterparty')),
            'goods': _clean_slash(cell(row, 'goods')),
            'payment_method': payment_method,
            'status': status,
            'trade_no': _cell_text(cell(row, 'trade_no')),
            'merchant_no': _clean_slash(cell(row, 'merchant_no')),
            'note': _clean_slash(cell(row, 'note')),
            'source': source,
        })
    stats = {'total': total, 'skipped_neutral': skipped_neutral, 'skipped_zero': skipped_zero}
    return source, entries, stats


def _pick_account(accounts, predicate):
    matches = [a for a in accounts if predicate(a)]
    if not matches:
        return None
    matches.sort(key=lambda a: (0 if a.get('active') else 1, 0 if a.get('channel') == 'bank' else 1))
    return matches[0]


def _card_bank_token(primary, match):
    """从带卡号的支付方式前缀里提取银行名，用于尾号重复时消歧。"""
    prefix = primary[:match.start()]
    prefix = re.sub(r'^(?:云闪付|支付宝|微信|财付通)\s*[-－—]?\s*', '', prefix.strip())
    return re.sub(r'(?:储蓄卡|信用卡|借记卡|银行卡|卡)$', '', prefix).strip(' -－—')


def _bank_name_matches(account, bank_token):
    bank = (account.get('bank') or '').strip()
    if not bank_token or not bank:
        return False
    return bank == bank_token or bank_token in bank or bank in bank_token


def _resolve_payment_match(accounts, source, payment_method):
    """按支付方式匹配账户，返回 account / reason / candidates。

    - 带 4 位卡号：先按尾号找候选账户。只有 1 个候选直接匹配（不看银行名）；
      多个候选时用支付方式里的银行名消歧；仍多个时再按启用状态（仅 1 个启用）；
      依然无法唯一确定则返回 ambiguous，阻止导入并列出候选，绝不随便猜。
    - 不带卡号（花呗 / 余额 / 零钱等）：先按账户名 / 机构名匹配，再退回渠道钱包。
    """
    empty = {'account': None, 'reason': 'unmatched', 'candidates': []}
    method = str(payment_method or '').strip()
    if not method:
        return empty
    primary = method.split('&')[0].strip()
    if not primary:
        return empty
    card = PAYMENT_CARD_RE.search(primary)
    if card:
        last4 = card.group(1)
        candidates = []
        for account in accounts:
            digits = ''.join(ch for ch in str(account.get('card_number') or '') if ch.isdigit())
            if digits.endswith(last4):
                candidates.append(account)
        if not candidates:
            return empty
        if len(candidates) == 1:
            return {'account': candidates[0], 'reason': None, 'candidates': []}
        bank_token = _card_bank_token(primary, card)
        if bank_token:
            narrowed = [a for a in candidates if _bank_name_matches(a, bank_token)]
            if not narrowed:
                return {'account': None, 'reason': 'ambiguous',
                        'candidates': _account_labels(candidates)}
            candidates = narrowed
            if len(candidates) == 1:
                return {'account': candidates[0], 'reason': None, 'candidates': []}
        active = [a for a in candidates if a.get('active')]
        if len(active) == 1:
            return {'account': active[0], 'reason': None, 'candidates': []}
        return {'account': None, 'reason': 'ambiguous',
                'candidates': _account_labels(candidates)}
    token = primary.replace('云闪付-', '').strip()
    if token:
        hit = _pick_account(accounts, lambda a: token in (a.get('bank') or '')
                            or token in (a.get('card_name') or ''))
        if hit:
            return {'account': hit, 'reason': None, 'candidates': []}
    if source == 'alipay':
        hit = _pick_account(accounts, lambda a: a.get('channel') == 'alipay')
        if hit:
            return {'account': hit, 'reason': None, 'candidates': []}
    if source == 'wechat':
        hit = _pick_account(accounts, lambda a: a.get('channel') == 'wechat')
        if hit:
            return {'account': hit, 'reason': None, 'candidates': []}
    return empty


def _account_labels(accounts):
    ordered = sorted(accounts, key=lambda a: (0 if a.get('active') else 1, a.get('id') or 0))
    return [f"{a.get('bank') or ''} · {a.get('card_name') or ''}".strip(' · ') for a in ordered]


def resolve_payment_account(accounts, source, payment_method):
    return _resolve_payment_match(accounts, source, payment_method)['account']


def prepare_import(conn, source, entries, stats):
    """把解析后的流水与账户/分类/已有单号对齐，生成导入预览或待写入列表。"""
    accounts = all_accounts(conn)
    existing_nos = {r['trade_no'] for r in conn.execute(
        "SELECT trade_no FROM transactions WHERE trade_no IS NOT NULL AND trade_no<>''").fetchall()}
    seen = set()
    duplicates = 0
    unmatched = {}
    ambiguous = {}
    unclassified = {}
    items = []

    for entry in entries:
        trade_no = entry.get('trade_no') or ''
        if trade_no and (trade_no in existing_nos or trade_no in seen):
            duplicates += 1
            continue
        if trade_no:
            seen.add(trade_no)
        match = _resolve_payment_match(accounts, source, entry.get('payment_method'))
        account = match['account']
        if not account:
            key = entry.get('payment_method') or '（空）'
            if match['reason'] == 'ambiguous':
                bucket = ambiguous.setdefault(key, {
                    'payment_method': key, 'count': 0, 'candidates': match['candidates']})
                bucket['count'] += 1
                items.append(dict(entry, account_id=None, account_label='', category='',
                                  error='卡号尾号对应多个账户'))
            else:
                unmatched[key] = unmatched.get(key, 0) + 1
                items.append(dict(entry, account_id=None, account_label='', category='',
                                  error='未匹配到账户'))
            continue
        account_label = f"{account['bank']} · {account['card_name']}"
        category = account.get('category_name') or ''
        error = ''
        if not category:
            bucket = unclassified.setdefault(account_label, {
                'account_id': account['id'], 'account': account_label, 'count': 0})
            bucket['count'] += 1
            error = '账户未关联分类'
        items.append(dict(entry, account_id=account['id'], account_label=account_label,
                          category=category, error=error))

    pending = [it for it in items if not it['error']]
    preview_items = [{
        'tx_time': it['tx_time'], 'tx_date': it['tx_date'], 'kind': it['kind'],
        'amount': it['amount'], 'counterparty': it['counterparty'], 'goods': it['goods'],
        'payment_method': it['payment_method'], 'status': it['status'],
        'trade_no': it['trade_no'], 'merchant_no': it['merchant_no'], 'note': it['note'],
        'source': it['source'], 'account_id': it['account_id'],
        'account_label': it['account_label'], 'category': it['category'],
        'error': it['error'],
    } for it in items[:15]]

    unmatched_list = [{'payment_method': k, 'count': v} for k, v in unmatched.items()]
    ambiguous_list = list(ambiguous.values())
    unclassified_list = list(unclassified.values())
    plan = {
        'source': source,
        'source_label': IMPORT_SOURCE_LABELS.get(source, source),
        'total': stats['total'],
        'importable': len(pending),
        'duplicates': duplicates,
        'skipped_neutral': stats['skipped_neutral'],
        'skipped_zero': stats['skipped_zero'],
        'unmatched': unmatched_list,
        'ambiguous': ambiguous_list,
        'unclassified': unclassified_list,
        'can_import': bool(pending) and not unmatched_list and not ambiguous_list and not unclassified_list,
        'items': preview_items,
        'pending': pending,
    }
    return plan


def _import_public(plan):
    return {k: v for k, v in plan.items() if k != 'pending'}


def _import_block_message(plan):
    parts = []
    if plan['unmatched']:
        parts.append('以下支付方式无法关联已有账户：' + '、'.join(
            f"{u['payment_method']}（{u['count']} 笔）" for u in plan['unmatched']))
    if plan.get('ambiguous'):
        parts.append('以下支付方式卡号尾号对应多个账户，无法唯一确定：' + '、'.join(
            f"{u['payment_method']}（候选：{' / '.join(u['candidates'])}，{u['count']} 笔）"
            for u in plan['ambiguous']))
    if plan['unclassified']:
        parts.append('以下账户尚未关联分类：' + '、'.join(
            f"{u['account']}（{u['count']} 笔）" for u in plan['unclassified']))
    if not parts:
        return ''
    return '；'.join(parts) + '。请先到「银行卡管理」处理（补齐或修改账户卡号 / 停用重复账户 / 关联分类）后再重新导入。'


@app.post('/api/transactions/import')
def import_transactions():
    file = request.files.get('file')
    if not file or not file.filename:
        return jsonify(error='请选择要导入的账单文件'), 400
    blob = file.read(IMPORT_MAX_BYTES + 1)
    preview_only = str(request.form.get('preview') or request.args.get('preview') or '').lower() in ('1', 'true', 'yes')
    conn = connect()
    try:
        source, entries, stats = parse_statement_file(file.filename, blob)
        plan = prepare_import(conn, source, entries, stats)
        if preview_only:
            return jsonify(ok=True, **_import_public(plan))
        block_msg = _import_block_message(plan)
        if block_msg:
            return jsonify(error=block_msg, **_import_public(plan)), 400
        if plan['importable'] <= 0:
            return jsonify(error='没有可导入的新账单（可能已全部导入，或均为不计收支 / 0 元记录）',
                           **_import_public(plan)), 400
        for item in plan['pending']:
            insert_transaction(
                conn, item['kind'], item['amount'], item['category'], item['tx_date'],
                item['note'], item['account_id'], mood='', impulse=0,
                details={k: item.get(k, '') for k in TX_DETAIL_FIELDS})
        conn.commit()
        return jsonify(ok=True, source=source, source_label=IMPORT_SOURCE_LABELS.get(source, source),
                       total=plan['total'], imported=plan['importable'],
                       duplicates=plan['duplicates'], skipped_neutral=plan['skipped_neutral'],
                       skipped_zero=plan['skipped_zero'])
    except ValueError as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    except Exception as e:
        conn.rollback()
        return jsonify(error=f'导入失败：{e}'), 400
    finally:
        conn.close()


@app.post('/api/transactions')
def add_transaction():
    d = request.get_json(force=True); conn = connect()
    try:
        p = validate_transaction(conn, d)
        tid = insert_transaction(conn, p['kind'], p['amount'], p['category'], p['tx_date'],
                                 p['note'], p['account_id'], p['mood'], p['impulse'],
                                 details={k: p[k] for k in TX_DETAIL_FIELDS})
        conn.commit()
        return jsonify(ok=True, id=tid)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.put('/api/transactions/<int:tid>')
def edit_transaction(tid):
    d = request.get_json(force=True); conn = connect()
    try:
        old = conn.execute('SELECT * FROM transactions WHERE id=?', (tid,)).fetchone()
        if not old:
            raise ValueError('账单不存在')
        tx_effect_reverse(conn, old)
        p = validate_transaction(conn, d, old)
        account_name = '未指定账户'
        if p['account_id']:
            a = conn.execute('SELECT bank,card_name FROM accounts WHERE id=?', (p['account_id'],)).fetchone()
            if not a:
                raise ValueError('选择的账户不存在')
            account_name = f"{a['bank']} · {a['card_name']}"
        conn.execute(
            'UPDATE transactions SET kind=?,amount=?,category=?,account=?,tx_date=?,note=?,account_id=?,'
            'effect_applied=0,mood=?,impulse=?,tx_time=?,counterparty=?,goods=?,payment_method=?,status=?,'
            'trade_no=?,merchant_no=?,source=? WHERE id=?',
            (p['kind'], p['amount'], p['category'], account_name, p['tx_date'], p['note'],
             p['account_id'], p['mood'], p['impulse'], p['tx_time'], p['counterparty'], p['goods'],
             p['payment_method'], p['status'], p['trade_no'], p['merchant_no'], p['source'], tid))
        tx = conn.execute('SELECT * FROM transactions WHERE id=?', (tid,)).fetchone()
        tx_effect_apply(conn, tx)
        conn.commit()
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.delete('/api/transactions/<int:tid>')
def delete_transaction(tid):
    conn = connect()
    try:
        tx = conn.execute('SELECT * FROM transactions WHERE id=?', (tid,)).fetchone()
        if not tx:
            raise ValueError('账单不存在')
        tx_effect_reverse(conn, tx)
        conn.execute('DELETE FROM transactions WHERE id=?', (tid,))
        conn.commit()
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.post('/api/transactions/batch-delete')
def batch_delete_transactions():
    """批量删除账单：在一个事务里撤销每笔账单的余额/信用卡联动后删除。

    任一 id 不存在或校验失败则整批回滚，不会删一半。
    """
    d = request.get_json(silent=True) or {}
    raw_ids = d.get('ids')
    if not isinstance(raw_ids, list) or not raw_ids:
        return jsonify(error='请先选择要删除的账单'), 400
    ids = []
    for value in raw_ids:
        try:
            n = int(value)
        except (TypeError, ValueError):
            return jsonify(error='账单编号不正确'), 400
        if n <= 0:
            return jsonify(error='账单编号不正确'), 400
        ids.append(n)
    ids = list(dict.fromkeys(ids))
    if len(ids) > 500:
        return jsonify(error='一次最多批量删除 500 笔账单'), 400

    conn = connect()
    try:
        placeholders = ','.join('?' * len(ids))
        rows = conn.execute(
            f'SELECT * FROM transactions WHERE id IN ({placeholders})', ids).fetchall()
        if len(rows) != len(ids):
            raise ValueError('部分账单不存在或已被删除，请刷新后重试')
        rows_by_id = {r['id']: r for r in rows}
        for tid in ids:
            tx_effect_reverse(conn, rows_by_id[tid])
            conn.execute('DELETE FROM transactions WHERE id=?', (tid,))
        conn.commit()
        return jsonify(ok=True, deleted=len(ids))
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.get('/api/transfers')
def get_transfers():
    conn = connect()
    rows = conn.execute('''SELECT t.*,fa.bank AS from_bank,fa.card_name AS from_name,fa.card_type AS from_type,
        ta.bank AS to_bank,ta.card_name AS to_name,ta.card_type AS to_type FROM transfers t
        LEFT JOIN accounts fa ON fa.id=t.from_account_id LEFT JOIN accounts ta ON ta.id=t.to_account_id
        ORDER BY t.tx_date DESC,t.id DESC''').fetchall()
    result = [dict(r) for r in rows]; conn.close()
    return jsonify(result)

@app.post('/api/transfers')
def add_transfer():
    d = request.get_json(force=True); conn = connect()
    try:
        src = int(d.get('from_account_id') or 0); dst = int(d.get('to_account_id') or 0)
        amount = round(float(d.get('amount') or 0), 2)
        if not src or not dst or src == dst: raise ValueError('请选择不同的转出和转入账户')
        if amount <= 0: raise ValueError('金额必须大于0')
        fa = conn.execute('SELECT * FROM accounts WHERE id=?', (src,)).fetchone()
        ta = conn.execute('SELECT * FROM accounts WHERE id=?', (dst,)).fetchone()
        if not fa or not ta: raise ValueError('账户不存在')
        if fa['card_type'] == 'credit': raise ValueError('暂不支持从信用卡转出，请选择借记卡或电子钱包作为转出账户')
        typ = 'repayment' if ta['card_type'] == 'credit' else 'transfer'
        conn.execute('INSERT INTO transfers(from_account_id,to_account_id,amount,transfer_type,tx_date,note) VALUES(?,?,?,?,?,?)',
                     (src, dst, amount, typ, d.get('tx_date', date.today().isoformat()), str(d.get('note',''))[:500]))
        if fa['balance_mode'] == 'auto': conn.execute('UPDATE accounts SET balance=balance-? WHERE id=?', (amount, src))
        if ta['balance_mode'] == 'auto':
            if ta['card_type'] == 'credit': conn.execute('UPDATE accounts SET credit_used=MAX(0,credit_used-?) WHERE id=?', (amount, dst))
            else: conn.execute('UPDATE accounts SET balance=balance+? WHERE id=?', (amount, dst))
        conn.commit()
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.delete('/api/transfers/<int:transfer_id>')
def delete_transfer(transfer_id):
    conn = connect()
    try:
        t = conn.execute('SELECT * FROM transfers WHERE id=?', (transfer_id,)).fetchone()
        if not t: raise ValueError('转账记录不存在')
        src = conn.execute('SELECT * FROM accounts WHERE id=?', (t['from_account_id'],)).fetchone()
        dst = conn.execute('SELECT * FROM accounts WHERE id=?', (t['to_account_id'],)).fetchone()
        amount = t['amount']
        # Undo original transfer effects using the current auto/manual mode.
        if src and src['balance_mode'] == 'auto' and src['card_type'] == 'debit':
            conn.execute('UPDATE accounts SET balance=balance+? WHERE id=?', (amount, src['id']))
        if dst and dst['balance_mode'] == 'auto':
            if dst['card_type'] == 'credit':
                conn.execute('UPDATE accounts SET credit_used=credit_used+? WHERE id=?', (amount, dst['id']))
            else:
                conn.execute('UPDATE accounts SET balance=balance-? WHERE id=?', (amount, dst['id']))
        conn.execute('DELETE FROM transfers WHERE id=?', (transfer_id,))
        conn.commit()
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()

@app.get('/api/stats')
def stats():
    try:
        p = normalize_period(request.args)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    conn = connect()
    try:
        result = stats_payload(conn, p)
    finally:
        conn.close()
    return jsonify(result)

@app.get('/api/lab/cooling')
def get_cooling():
    conn = connect()
    try:
        return jsonify(cooling_payload(conn))
    finally:
        conn.close()


@app.post('/api/lab/cooling')
def create_cooling():
    d = request.get_json(silent=True) or {}
    conn = connect()
    try:
        p = parse_cooling_payload(conn, d)
        today = date.today()
        unlock = today + timedelta(days=p['cooling_days'])
        cur = conn.execute(
            'INSERT INTO cooling_items(name,amount,category,account_id,note,cooling_days,'
            'created_date,unlock_date,status) VALUES(?,?,?,?,?,?,?,?,?)',
            (p['name'], p['amount'], p['category'], p['account_id'], p['note'],
             p['cooling_days'], today.isoformat(), unlock.isoformat(), 'cooling'))
        conn.commit()
        return jsonify(ok=True, id=cur.lastrowid, unlock_date=unlock.isoformat())
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.post('/api/lab/cooling/<int:item_id>/decide')
def decide_cooling(item_id):
    d = request.get_json(silent=True) or {}
    decision = str(d.get('decision', '')).strip().lower()
    if decision not in ('bought', 'skipped'):
        return jsonify(error='决策不正确'), 400
    conn = connect()
    try:
        item = conn.execute('SELECT * FROM cooling_items WHERE id=?', (item_id,)).fetchone()
        if not item:
            raise ValueError('冷静室项目不存在')
        if item['status'] != 'cooling':
            raise ValueError('这个项目已经做过决定了')
        today = date.today()
        unlock = datetime.strptime(item['unlock_date'], '%Y-%m-%d').date()
        if decision == 'bought':
            if today < unlock:
                raise ValueError(f"冷静期还没结束，还需要 {max(0, (unlock - today).days)} 天")
            note = item['note'] or item['name']
            tid = insert_transaction(conn, 'expense', float(item['amount']), item['category'],
                                     today.isoformat(), note, item['account_id'], '', 0)
            conn.execute("UPDATE cooling_items SET status='bought',decided_date=?,transaction_id=? WHERE id=?",
                         (today.isoformat(), tid, item_id))
        else:
            conn.execute("UPDATE cooling_items SET status='skipped',decided_date=?,saved_amount=? WHERE id=?",
                         (today.isoformat(), float(item['amount']), item_id))
        conn.commit()
        return jsonify(ok=True, decision=decision, **cooling_payload(conn))
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.delete('/api/lab/cooling/<int:item_id>')
def delete_cooling(item_id):
    conn = connect()
    try:
        item = conn.execute('SELECT * FROM cooling_items WHERE id=?', (item_id,)).fetchone()
        if not item:
            raise ValueError('冷静室项目不存在')
        if item['status'] != 'cooling':
            raise ValueError('已做出决定的项目会保留在历史记录中')
        conn.execute('DELETE FROM cooling_items WHERE id=?', (item_id,))
        conn.commit()
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.get('/api/lab/mood')
def get_mood_stats():
    try:
        month = normalize_month(request.args.get('month'))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    conn = connect()
    try:
        return jsonify(mood_payload(conn, month))
    finally:
        conn.close()


@app.get('/api/lab/parallel')
def get_parallel_data():
    conn = connect()
    try:
        return jsonify(parallel_payload(conn))
    finally:
        conn.close()


@app.get('/api/lab/capsules')
def get_capsules():
    conn = connect()
    try:
        return jsonify(capsule_payload(conn))
    finally:
        conn.close()


@app.post('/api/lab/capsules')
def create_capsule():
    d = request.get_json(silent=True) or {}
    conn = connect()
    try:
        p = parse_capsule_payload(d)
        cur = conn.execute(
            'INSERT INTO time_capsules(title,message,target_date,target_amount,created_date) '
            'VALUES(?,?,?,?,?)',
            (p['title'], p['message'], p['target_date'], p['target_amount'], date.today().isoformat()))
        conn.commit()
        return jsonify(ok=True, id=cur.lastrowid)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.post('/api/lab/capsules/<int:capsule_id>/open')
def open_capsule(capsule_id):
    conn = connect()
    try:
        row = conn.execute('SELECT * FROM time_capsules WHERE id=?', (capsule_id,)).fetchone()
        if not row:
            raise ValueError('时间胶囊不存在')
        item = dict(row)
        target = datetime.strptime(item['target_date'], '%Y-%m-%d').date()
        today = date.today()
        if today < target:
            raise ValueError(f"还没到打开时间，还需要 {max(0, (target - today).days)} 天")
        if not item['opened_at']:
            conn.execute('UPDATE time_capsules SET opened_at=? WHERE id=?',
                         (today.isoformat(), capsule_id))
            conn.commit()
        item['opened_at'] = item['opened_at'] or today.isoformat()
        return jsonify(ok=True, item=item, comparison=capsule_comparison(conn, item, today))
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.delete('/api/lab/capsules/<int:capsule_id>')
def delete_capsule(capsule_id):
    conn = connect()
    try:
        if not conn.execute('SELECT id FROM time_capsules WHERE id=?', (capsule_id,)).fetchone():
            raise ValueError('时间胶囊不存在')
        conn.execute('DELETE FROM time_capsules WHERE id=?', (capsule_id,))
        conn.commit()
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.get('/api/lab/challenges')
def get_challenges():
    conn = connect()
    try:
        return jsonify(challenge_payload(conn))
    finally:
        conn.close()


@app.post('/api/lab/challenges')
def create_challenge():
    d = request.get_json(silent=True) or {}
    conn = connect()
    try:
        p = parse_challenge_payload(conn, d)
        cur = conn.execute(
            'INSERT INTO spending_challenges(title,category,start_date,end_date,active) VALUES(?,?,?,?,?)',
            (p['title'], p['category'], p['start_date'], p['end_date'], p['active']))
        conn.commit()
        return jsonify(ok=True, id=cur.lastrowid)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.put('/api/lab/challenges/<int:challenge_id>')
def update_challenge(challenge_id):
    d = request.get_json(silent=True) or {}
    conn = connect()
    try:
        row = conn.execute('SELECT * FROM spending_challenges WHERE id=?', (challenge_id,)).fetchone()
        if not row:
            raise ValueError('挑战不存在')
        p = parse_challenge_payload(conn, d, dict(row))
        conn.execute('UPDATE spending_challenges SET title=?,category=?,start_date=?,end_date=?,active=? WHERE id=?',
                     (p['title'], p['category'], p['start_date'], p['end_date'], p['active'], challenge_id))
        conn.commit()
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.delete('/api/lab/challenges/<int:challenge_id>')
def delete_challenge(challenge_id):
    conn = connect()
    try:
        if not conn.execute('SELECT id FROM spending_challenges WHERE id=?', (challenge_id,)).fetchone():
            raise ValueError('挑战不存在')
        conn.execute('DELETE FROM spending_challenges WHERE id=?', (challenge_id,))
        conn.commit()
        return jsonify(ok=True)
    except Exception as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    finally:
        conn.close()


@app.get('/api/lab/sbti')
def get_sbti():
    conn = connect()
    try:
        return jsonify(sbti_payload(conn))
    finally:
        conn.close()


@app.get('/api/lab/blindbox')
def get_blindbox():
    conn = connect()
    try:
        return jsonify(blindbox_payload(conn))
    finally:
        conn.close()


def correction_prompt(prompt, issues):
    lines = ['', '', '【校对反馈】你上一次的输出出现了下面这些与账本不符或缺乏依据的内容：']
    for item in issues[:8]:
        lines.append(f'- {item}')
    lines.append('请重写全文，只使用上面【账本事实】里出现过的金额、比例和结论；'
                 '无法在事实中找到依据的判断请直接删掉，不要解释，不要保留原来的数字。')
    return prompt + '\n'.join(lines)


def generation_stream(kind, prompt, ctx, cfg, meta, temperature, num_predict, fallback_text):
    """统一的 SSE 生成链路：流式输出 → 事实校验 → 定向重试 → 确定性兜底。"""

    def stream():
        yield sse('start', {**meta, 'kind': kind, 'model': cfg['model'],
                            'provider': cfg.get('provider'), 'base_url': cfg['base_url']})
        text = ''
        try:
            for chunk in llm_stream_text(prompt, cfg, temperature=temperature, num_predict=num_predict):
                text += chunk
                yield sse('delta', {'text': chunk})
        except LLMError as e:
            yield sse('error', {'error': str(e)})
            return
        except Exception as e:
            yield sse('error', {'error': f'生成失败：{e}'})
            return

        audit = audit_ai_output(text, ctx)
        if audit['ok']:
            yield sse('done', {**meta, 'kind': kind, 'model': cfg['model'],
                               'audit': {'ok': True, 'warnings': audit['warnings'],
                                         'checked': audit['checked']}})
            return

        yield sse('audit', {'ok': False, 'issues': audit['issues'], 'stage': 'retry'})
        corrected = ''
        try:
            corrected = llm_complete_text(correction_prompt(prompt, audit['issues']), cfg,
                                          temperature=temperature, num_predict=num_predict)
        except LLMError:
            corrected = ''
        if corrected:
            second = audit_ai_output(corrected, ctx)
            if second['ok']:
                yield sse('replace', {'text': corrected, 'reason': 'retry'})
                yield sse('done', {**meta, 'kind': kind, 'model': cfg['model'],
                                   'audit': {'ok': True, 'retried': True,
                                             'warnings': second['warnings']}})
                return
        yield sse('replace', {'text': fallback_text, 'reason': 'fallback',
                              'issues': audit['issues']})
        yield sse('done', {**meta, 'kind': kind, 'model': cfg['model'],
                           'audit': {'ok': False, 'fallback': True, 'issues': audit['issues']}})

    return Response(stream(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'})


@app.post('/api/roast')
def roast():
    d = request.get_json(silent=True) or {}
    try:
        month = normalize_month(d.get('month'))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    conn = connect()
    try:
        ctx = build_fact_pack(conn, month)
        prompt = build_roast_prompt(conn, month)
    finally:
        conn.close()

    cfg = load_ai_config()
    return generation_stream('roast', prompt, ctx, cfg, {'month': month},
                             temperature=round(min(1.0, cfg['temperature'] + 0.4), 2),
                             num_predict=900, fallback_text=deterministic_roast_text(ctx))


@app.get('/api/backup')
def download_backup():
    try:
        buf = build_backup_bytes()
    except Exception as e:
        return jsonify(error=f'备份失败：{e}'), 500
    name = f"个人账本备份_{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
    return send_file(buf, mimetype='application/zip', as_attachment=True, download_name=name)


@app.post('/api/restore')
def restore_backup():
    if not password_matches(request.form.get('password')):
        return jsonify(error='访问密码不正确'), 401
    file = request.files.get('file')
    if not file or not file.filename:
        return jsonify(error='请选择备份文件'), 400
    blob = file.read(64 * 1024 * 1024 + 1)
    if len(blob) > 64 * 1024 * 1024:
        return jsonify(error='备份文件不能超过 64MB'), 400
    if not RESTORE_LOCK.acquire(blocking=False):
        return jsonify(error='已有恢复任务在进行，请稍后再试'), 409
    try:
        safety = restore_from_zip(blob)
        return jsonify(ok=True, backup=os.path.basename(safety) if safety else '',
                       message='数据已恢复，建议刷新页面')
    except zipfile.BadZipFile:
        return jsonify(error='这不是有效的 zip 备份文件'), 400
    except Exception as e:
        return jsonify(error=str(e)), 400
    finally:
        RESTORE_LOCK.release()


@app.get('/manifest.webmanifest')
def web_manifest():
    return send_from_directory(os.path.join(APP_DIR, 'static'), 'manifest.webmanifest',
                               mimetype='application/manifest+json')


@app.get('/sw.js')
def service_worker():
    resp = send_from_directory(os.path.join(APP_DIR, 'static'), 'sw.js',
                               mimetype='application/javascript')
    resp.headers['Service-Worker-Allowed'] = '/'
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


@app.get('/settings')
def settings_page():
    return render_template('settings.html')


@app.get('/api/export')
def export_csv():
    conn = connect()
    try:
        where = []; params = []
        day_arg = request.args.get('day') or request.args.get('date')
        month_arg = request.args.get('month')
        if day_arg:
            where.append('tx_date=?'); params.append(normalize_day(day_arg))
        elif month_arg:
            where.append('tx_date LIKE ?'); params.append(normalize_month(month_arg) + '%')
        kind = request.args.get('kind')
        if kind:
            where.append('kind=?'); params.append(kind)
        category = request.args.get('category')
        if category:
            where.append('category=?'); params.append(category)
        sql = ('SELECT tx_date,tx_time,kind,category,amount,account,note,mood,impulse,'
               'counterparty,goods,payment_method,status,trade_no,merchant_no,source '
               'FROM transactions')
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY tx_date,id'
        rows = conn.execute(sql, params).fetchall()
    except ValueError as e:
        return jsonify(error=str(e)), 400
    finally:
        conn.close()
    output = io.StringIO(); writer = csv.writer(output)
    writer.writerow(['日期','类型','分类','金额','账户','备注','心情','冲动消费',
                     '交易时间','交易对方','商品','支付方式','交易状态','交易单号','商户单号','来源'])
    for r in rows:
        mood = MOOD_MAP.get(r['mood'], {}).get('label', '')
        writer.writerow([r['tx_date'],'收入' if r['kind'] == 'income' else '支出',r['category'],
                         r['amount'],r['account'],r['note'],mood,'是' if r['impulse'] else '',
                         r['tx_time'] or '', r['counterparty'] or '', r['goods'] or '',
                         r['payment_method'] or '', r['status'] or '', r['trade_no'] or '',
                         r['merchant_no'] or '', CHANNEL_LABELS.get(r['source'] or '', '')])
    mem = io.BytesIO(output.getvalue().encode('utf-8-sig'))
    return send_file(mem, mimetype='text/csv', as_attachment=True, download_name='个人账单.csv')

@app.get('/api/model/status')
def model_status():
    cfg = load_ai_config()
    result = test_ai_connection(cfg)
    payload = dict(ok=result['ok'], provider=cfg.get('provider'), model=cfg['model'],
                   base_url=cfg['base_url'], models=result.get('models', [])[:20],
                   model_ready=result.get('model_ready', False))
    if not result['ok']:
        payload['error'] = result['message']
        payload['kind'] = result.get('kind')
    return jsonify(payload)


@app.get('/api/model/config')
@app.get('/api/settings')
@app.get('/api/config')
def get_model_config():
    return jsonify(config_public(load_ai_config()))


@app.post('/api/model/config')
@app.post('/api/settings')
@app.post('/api/config')
def save_model_config():
    d = request.get_json(silent=True) or {}
    conn = connect()
    try:
        current = load_ai_config(conn)
        p = validate_ai_payload(d, current)
        conn.execute("DELETE FROM app_settings WHERE key='ai.provider'")
        write_setting(conn, 'ai.base_url', p['base_url'])
        write_setting(conn, 'ai.model', p['model'])
        write_setting(conn, 'ai.api_key', p['api_key'])
        write_setting(conn, 'ai.temperature', f"{p['temperature']:.2f}")
        write_setting(conn, 'ai.timeout', f"{p['timeout']:.0f}")
        write_setting(conn, 'ai.updated_at', datetime.now().isoformat(timespec='seconds'))
        conn.commit()
    except ValueError as e:
        conn.rollback()
        return jsonify(error=str(e)), 400
    except Exception as e:
        conn.rollback()
        return jsonify(error=f'保存失败：{e}'), 500
    finally:
        conn.close()
    # 配置写入数据库后立即生效，后续请求直接读取，无需重启
    return jsonify(ok=True, message='已保存，下一次生成会立刻使用新配置',
                   config=config_public(load_ai_config()))


@app.post('/api/model/test')
def test_model_connection():
    d = request.get_json(silent=True) or {}
    current = load_ai_config()
    try:
        candidate = validate_ai_payload(d, current) if d else current
    except ValueError as e:
        return jsonify(ok=False, kind='input', message=str(e)), 400
    result = test_ai_connection(candidate)
    result['model'] = candidate['model']
    result['base_url'] = candidate['base_url']
    return jsonify(result)


@app.post('/api/report')
def generate_report():
    d = request.get_json(silent=True) or {}
    try:
        p = normalize_period(d)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    conn = connect()
    try:
        ctx = build_fact_pack(conn, p['month'], p['day'] or None)
    finally:
        conn.close()

    prompt = build_report_prompt(ctx)
    cfg = load_ai_config()
    meta = {'period': p['period'], 'label': p['label'], 'month': p['month'], 'day': p['day']}
    return generation_stream('report', prompt, ctx, cfg, meta,
                             temperature=min(0.4, float(cfg['temperature'])),
                             num_predict=900, fallback_text=deterministic_report_text(ctx))

@app.errorhandler(413)
def too_large(_e):
    return jsonify(error='文件过大：封面图不能超过 5MB，备份文件不能超过 64MB'), 413

if __name__ == '__main__':
    # 本地个人应用：默认只监听本机回环地址，避免把开启调试器的端口暴露到局域网。
    # 需要手机等局域网设备访问时，可设置环境变量 APP_HOST=0.0.0.0 后启动。
    app.run(host=os.environ.get('APP_HOST', '127.0.0.1'),
            port=int(os.environ.get('APP_PORT', '5009')),
            debug=True, use_reloader=True)
