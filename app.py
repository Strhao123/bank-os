import csv, hmac, io, json, os, secrets, shutil, sqlite3, tempfile, threading, urllib.error, urllib.request, uuid, zipfile
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit
from flask import Flask, Response, jsonify, redirect, render_template, request, send_file, send_from_directory, session, url_for

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get('DATA_DIR', os.path.join(APP_DIR, 'data'))
DB_PATH = os.path.join(DATA_DIR, 'ledger.db')
COVER_DIR = os.path.join(APP_DIR, 'static', 'uploads', 'covers')
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(COVER_DIR, exist_ok=True)

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 64 * 1024 * 1024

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

EXPENSE_CATEGORIES = ['餐饮','交通','购物','居家','娱乐','医疗','教育','人情','其他']
INCOME_CATEGORIES = ['工资','奖金','兼职','投资收入','退款','其他']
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
DEFAULT_OLLAMA_BASE = 'http://127.0.0.1:11434'
# 默认使用轻量中文模型：3B / Q4_K_M 约占用 2.5GB 内存，普通笔记本可离线运行。
DEFAULT_OLLAMA_MODEL = 'qwen2.5:3b'


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout=5000')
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
        cover_image TEXT DEFAULT '')''')
    # 机构分组的自定义顺序：name 存分组键（银行名，或「微信」「支付宝」）
    conn.execute('''CREATE TABLE IF NOT EXISTS group_order (
        name TEXT PRIMARY KEY, sort_order INTEGER NOT NULL DEFAULT 0)''')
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
    for name, decl in [('account_id','INTEGER'),('effect_applied','INTEGER NOT NULL DEFAULT 0'),
                       ('mood',"TEXT DEFAULT ''"),('impulse','INTEGER NOT NULL DEFAULT 0')]:
        if name not in tx_columns:
            try:
                conn.execute(f'ALTER TABLE transactions ADD COLUMN {name} {decl}')
            except sqlite3.OperationalError as exc:
                # 并发请求可能同时执行迁移，忽略另一请求已添加该列
                if 'duplicate column' not in str(exc).lower():
                    raise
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
    conn.commit()
    return conn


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
    sql = ('SELECT * FROM accounts' + (' WHERE active=1' if active_only else '')
           + ' ORDER BY sort_order, id DESC')
    return [dict(r) for r in conn.execute(sql).fetchall()]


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


def validate_transaction(data):
    kind = str(data.get('kind', '')).lower()
    if kind not in ('income','expense'):
        raise ValueError('收支类型不正确')
    try: amount = round(float(data.get('amount', 0)), 2)
    except Exception: raise ValueError('金额必须是数字')
    if amount <= 0: raise ValueError('金额必须大于0')
    category = str(data.get('category','其他')).strip() or '其他'
    tx_date = str(data.get('tx_date', date.today().isoformat()))
    try: tx_date = datetime.strptime(tx_date, '%Y-%m-%d').strftime('%Y-%m-%d')
    except Exception: raise ValueError('日期格式应为 YYYY-MM-DD')
    note = str(data.get('note','')).strip()[:500]
    account_id = data.get('account_id') or None
    account_id = int(account_id) if account_id else None
    mood = str(data.get('mood', '') or '').strip()
    if mood and mood not in MOOD_MAP:
        raise ValueError('心情选项不正确')
    impulse = parse_active(data.get('impulse', 0), 0)
    return kind, amount, category, tx_date, note, account_id, mood, impulse


def insert_transaction(conn, kind, amount, category, tx_date, note='', account_id=None,
                       mood='', impulse=0):
    """写入一条账单并立即应用账户余额/信用卡联动。调用方负责 commit/rollback。"""
    account_name = '未指定账户'
    if account_id:
        a = conn.execute('SELECT bank,card_name FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not a:
            raise ValueError('选择的账户不存在')
        account_name = f"{a['bank']} · {a['card_name']}"
    cur = conn.execute(
        'INSERT INTO transactions(kind,amount,category,account,tx_date,note,account_id,effect_applied,mood,impulse) '
        'VALUES(?,?,?,?,?,?,?,0,?,?)',
        (kind, amount, category, account_name, tx_date, note, account_id, mood, impulse))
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


def parse_account_payload(data, existing=None):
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

    return dict(bank=bank, card_name=card_name, card_type=card_type, debit_class=debit_class,
                purpose=purpose, balance=balance, balance_mode=mode, credit_limit=credit_limit,
                credit_used=credit_used, active=active, card_number=card_number, channel=channel,
                channel_account=channel_account, monthly_limit=monthly_limit)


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
    category = str(data.get('category', '其他')).strip() or '其他'
    if category not in EXPENSE_CATEGORIES:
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


def parse_challenge_payload(data, existing=None):
    ex = existing or {}
    title = str(data.get('title', ex.get('title', ''))).strip()[:80]
    if not title:
        raise ValueError('挑战名称不能为空')
    category = str(data.get('category', ex.get('category', '')) or '').strip()
    if category and category not in EXPENSE_CATEGORIES:
        raise ValueError('分类不正确')
    start_date = normalize_day(data.get('start_date', ex.get('start_date')))
    end_date = normalize_day(data.get('end_date', ex.get('end_date')))
    if start_date > end_date:
        raise ValueError('开始日期不能晚于结束日期')
    active = parse_active(data.get('active', ex.get('active', 1)), 1)
    return dict(title=title, category=category, start_date=start_date, end_date=end_date, active=active)


# ---------------- 金钱动物 ----------------

def money_animal_payload(conn, today=None):
    today = today or date.today()
    first = (today.replace(day=1) - timedelta(days=31 * 5)).replace(day=1).isoformat()
    rows = [dict(r) for r in conn.execute(
        'SELECT kind, amount, category, impulse FROM transactions WHERE tx_date>=?', (first,)).fetchall()]
    expenses = [r for r in rows if r['kind'] == 'expense']
    incomes = [r for r in rows if r['kind'] == 'income']
    total_expense = round(sum(float(r['amount']) for r in expenses), 2)
    total_income = round(sum(float(r['amount']) for r in incomes), 2)
    impulse_amount = round(sum(float(r['amount']) for r in expenses if r['impulse']), 2)
    by_cat = {}
    for r in expenses:
        by_cat[r['category']] = by_cat.get(r['category'], 0) + float(r['amount'])

    def share(cats):
        if not total_expense:
            return 0
        return sum(by_cat.get(c, 0) for c in cats) / total_expense * 100

    savings_rate = ((total_income - total_expense) / total_income * 100) if total_income else 0
    impulse_rate = impulse_amount / total_expense * 100 if total_expense else 0

    animals = {
        'squirrel': ('松鼠', '🐿️', '看见喜欢的东西就想囤起来',
                     ['对“限时优惠”比较敏感', '购物车经常是满的', '快乐来得很快']),
        'panda': ('熊猫', '🐼', '人生苦短，先吃好喝好',
                  ['餐饮和娱乐是你的主场', '愿意为好吃的排队', '钱包常常输给嘴']),
        'crane': ('候鸟', '🕊️', '钱花在路上，心也在路上',
                  ['交通出行占比高', '喜欢换个地方待着', '把体验看得比物品重']),
        'owl': ('猫头鹰', '🦉', '愿意为成长和健康买单',
                ['教育/医疗支出更突出', '花钱偏长期主义', '喜欢在安静里变强']),
        'dolphin': ('海豚', '🐬', '人情往来是你的温柔开销',
                    ['人情支出占比高', '重视关系和陪伴', '常常替别人先想到']),
        'ant': ('蚂蚁', '🐜', '把家收拾得稳稳当当',
                ['居家支出占比高', '喜欢把生活安排妥帖', '在小事上很认真']),
        'fox': ('狐狸', '🦊', '会攒也会算，钱包比较聪明',
                ['结余率不错', '冲动消费较少', '花钱有自己的算盘']),
        'cat': ('猫', '🐱', '随性自在，花得开心就好',
                ['消费结构比较均衡', '没有明显偏科', '舒服最重要']),
    }

    if not total_expense:
        key = 'cat'
        evidence = ['还没有足够的支出数据']
    elif share(['购物']) >= 25 or impulse_rate >= 20:
        key = 'squirrel'
        evidence = [f'购物占支出 {share(["购物"]):.0f}%', f'冲动消费占 {impulse_rate:.0f}%']
    elif share(['餐饮', '娱乐']) >= 35:
        key = 'panda'
        evidence = [f'餐饮+娱乐占支出 {share(["餐饮", "娱乐"]):.0f}%']
    elif share(['交通']) >= 20:
        key = 'crane'
        evidence = [f'交通占支出 {share(["交通"]):.0f}%']
    elif share(['教育', '医疗']) >= 20:
        key = 'owl'
        evidence = [f'教育+医疗占支出 {share(["教育", "医疗"]):.0f}%']
    elif share(['人情']) >= 15:
        key = 'dolphin'
        evidence = [f'人情占支出 {share(["人情"]):.0f}%']
    elif share(['居家']) >= 20:
        key = 'ant'
        evidence = [f'居家占支出 {share(["居家"]):.0f}%']
    elif savings_rate >= 30 and impulse_rate < 10:
        key = 'fox'
        evidence = [f'结余率 {savings_rate:.0f}%', f'冲动消费占 {impulse_rate:.0f}%']
    else:
        key = 'cat'
        evidence = ['消费结构比较均衡']

    name, emoji, tagline, traits = animals[key]
    return {
        'animal': {'key': key, 'name': name, 'emoji': emoji, 'tagline': tagline, 'traits': traits},
        'evidence': evidence,
        'stats': {
            'total_expense': total_expense,
            'total_income': total_income,
            'savings_rate': round(savings_rate, 1),
            'impulse_rate': round(impulse_rate, 1),
            'top_category': max(by_cat.items(), key=lambda kv: kv[1])[0] if by_cat else '',
            'range_start': first,
        },
    }


# ---------------- 账单盲盒 ----------------

def blindbox_payload(conn, today=None):
    today = today or date.today()
    row = conn.execute(
        'SELECT t.*, a.bank, a.card_name FROM transactions t LEFT JOIN accounts a ON a.id=t.account_id '
        'WHERE substr(t.tx_date,6,5)=? AND substr(t.tx_date,1,4)<? ORDER BY RANDOM() LIMIT 1',
        (today.strftime('%m-%d'), str(today.year))).fetchone()
    reason = 'same_day'
    if not row:
        reason = 'old'
        row = conn.execute(
            'SELECT t.*, a.bank, a.card_name FROM transactions t LEFT JOIN accounts a ON a.id=t.account_id '
            'WHERE tx_date<=? ORDER BY RANDOM() LIMIT 1',
            ((today - timedelta(days=7)).isoformat(),)).fetchone()
    if not row:
        reason = 'recent'
        row = conn.execute(
            'SELECT t.*, a.bank, a.card_name FROM transactions t LEFT JOIN accounts a ON a.id=t.account_id '
            'WHERE tx_date<? ORDER BY RANDOM() LIMIT 1', (today.isoformat(),)).fetchone()
    if not row:
        return {'found': False}
    item = dict(row)
    d = datetime.strptime(item['tx_date'], '%Y-%m-%d').date()
    return {'found': True, 'transaction': item, 'reason': reason,
            'days_ago': max(0, (today - d).days), 'years_ago': max(0, today.year - d.year)}


# ---------------- AI 毒舌管家 ----------------

def build_roast_prompt(conn, month):
    p = period_from_month(month)
    stats = stats_payload(conn, p)
    mood = mood_payload(conn, month)
    cooling = cooling_payload(conn)
    expense_cats = [c for c in stats['categories'] if c['kind'] == 'expense'][:5]
    top_lines = [f"- {c['category']}：{c['amount']:.2f} 元" for c in expense_cats] or ['- 本月没有支出']
    mood_line = '；'.join(
        f"{m['emoji']}{m['label']} {m['amount']:.2f} 元" for m in mood['moods'] if m['count'])[:200] or '没有记录心情'
    lines = [
        '你是一个毒舌但善良的个人财务管家。请根据下面真实账本数据，写一段中文“月度财务吐槽”。',
        '',
        '要求：',
        '1. 毒舌、幽默，但不人身攻击、不制造焦虑、不说教。',
        '2. 只能引用给定数字，禁止编造任何金额或事实。',
        '3. 必须严格使用三个二级标题：## 管家开场、## 本月审判、## 一句忠告。',
        '4. 250-400 字，短段落，不用 Markdown 表格。',
        '5. 结尾单独一行：本吐槽由本地模型生成，仅供娱乐。',
        '',
        '【账本数据】',
        f"统计月份：{month}",
        f"收入 {stats['income']:.2f} 元；支出 {stats['expense']:.2f} 元；结余 {stats['balance']:.2f} 元；{stats['count']} 笔账单",
        '支出 Top 5：',
        *top_lines,
        f"冲动消费：{mood['impulse']['amount']:.2f} 元，占支出 {mood['impulse']['percent']:.1f}%；心情记录：{mood_line}",
        f"冷静室：{cooling['summary']['cooling_count']} 件冷却中，累计省下 {cooling['summary']['saved_total']:.2f} 元",
        '',
        '请直接输出吐槽正文，不要复述数据清单。',
    ]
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


def build_day_report_prompt(ctx):
    cur, prev = ctx['current'], ctx['previous']
    total_expense = cur['expense'] or 1
    expense_cats = [c for c in ctx['categories'] if c['kind'] == 'expense'][:8]
    income_cats = [c for c in ctx['categories'] if c['kind'] == 'income'][:6]
    lines = [
        '你是一名严谨、克制的个人财务分析师。请根据下面这位用户的真实账本数据，撰写一份中文单日财务分析报告。',
        '',
        '写作要求：',
        '1. 只能依据给定数据，不得编造收入、支出、账户或投资行为。',
        '2. 必须严格使用这四个二级标题，标题文字不得改动：## 当日概览、## 收支结构、## 账户与额度、## 后续建议。',
        '3. 结论要具体，直接引用给出的金额与百分比；避免空泛口号与夸张措辞。',
        '4. 不要输出 Markdown 表格，使用短段落和短列表，全文 300-450 字。',
        '5. 同一条建议只写一次，不要在不同小节重复表述。',
        '6. 后续建议只给方向性做法（如控制某类支出、关注超限账户），禁止设定具体花费目标或存款金额；报告中出现的任何数字都必须与上方数据完全一致，不得自行推算新数字。',
        '7. 结尾单独一行注明：本报告由本地模型生成，仅供参考。',
        '',
        '【账本数据】',
        f"统计日期：{ctx['label']}",
        f"当日收入：{cur['income']:.2f} 元；当日支出：{cur['expense']:.2f} 元；结余：{cur['balance']:.2f} 元；记账笔数：{cur['count']}",
        f"上一日（{ctx['previous_label']}）收入：{prev['income']:.2f} 元；支出：{prev['expense']:.2f} 元；结余：{prev['balance']:.2f} 元",
        f"账户总资产（借记卡与电子钱包余额）：{ctx['assets']:.2f} 元；信用卡欠款：{ctx['liabilities']:.2f} 元；净资产：{ctx['net_assets']:.2f} 元",
    ]
    if cur['income'] > 0:
        lines.append(f"当日结余率：{(cur['balance'] / cur['income'] * 100):.1f}%")
    lines.append(f"与上一日相比，支出变化 {cur['expense'] - prev['expense']:+.2f} 元。")
    lines.append('')
    lines.append('支出分类（按金额降序）：')
    if expense_cats:
        for c in expense_cats:
            lines.append(f"- {c['category']}：{c['amount']:.2f} 元，占支出 {c['amount'] / total_expense * 100:.1f}%")
    else:
        lines.append('- 当日无支出记录')
    lines.append('收入分类：')
    if income_cats:
        for c in income_cats:
            lines.append(f"- {c['category']}：{c['amount']:.2f} 元")
    else:
        lines.append('- 当日无收入记录')
    lines.append('')
    limit_cards = [a for a in ctx['accounts'] if a['monthly_limit'] > 0]
    if limit_cards:
        lines.append('设置了月消费上限的账户（“月限额”是当月最多可以花的上限，不是要花完的目标）：')
        for a in limit_cards:
            used = a['month_used']
            if used > a['monthly_limit']:
                state = f"已超限 {used - a['monthly_limit']:.2f} 元"
            else:
                state = f"剩余额度 {a['monthly_limit'] - used:.2f} 元"
            rate = used / a['monthly_limit'] * 100
            lines.append(f"- {a['bank']} · {a['card_name']}：月限额 {a['monthly_limit']:.2f} 元，"
                         f"本月已用 {used:.2f} 元（{rate:.0f}%），{state}")
    else:
        lines.append('所有账户均未设置月消费上限（不限额，无需讨论额度使用）。')
    active_used = len([a for a in ctx['accounts'] if a['month_used'] > 0])
    lines.append(f'本月有 {active_used} 个账户产生过交易记录（并非没有交易）；账户总资产 {ctx["assets"]:.2f} 元，'
                 f'信用卡欠款 {ctx["liabilities"]:.2f} 元，净资产 {ctx["net_assets"]:.2f} 元。')
    lines.append('')
    lines.append('请直接输出报告正文，不要复述这些数据清单。')
    return '\n'.join(lines)


def build_report_prompt(ctx):
    if ctx.get('period') == 'day':
        return build_day_report_prompt(ctx)
    cur, prev = ctx['current'], ctx['previous']
    total_expense = cur['expense'] or 1
    expense_cats = [c for c in ctx['categories'] if c['kind'] == 'expense'][:8]
    income_cats = [c for c in ctx['categories'] if c['kind'] == 'income'][:6]
    lines = [
        '你是一名严谨、克制的个人财务分析师。请根据下面这位用户的真实账本数据，撰写一份中文月度财务分析报告。',
        '',
        '写作要求：',
        '1. 只能依据给定数据，不得编造收入、支出、账户或投资行为。',
        '2. 必须严格使用这四个二级标题，标题文字不得改动：## 本期概览、## 收支结构、## 账户与额度、## 下月建议。',
        '3. 结论要具体，直接引用给出的金额与百分比；避免空泛口号与夸张措辞。',
        '4. 不要输出 Markdown 表格，使用短段落和短列表，全文 350-500 字。',
        '5. 同一条建议只写一次，不要在不同小节重复表述。',
        '6. 下月建议只给方向性做法（如控制某类支出、关注超限账户），禁止设定具体花费目标或存款金额；报告中出现的任何数字都必须与上方数据完全一致，不得自行推算新数字。',
        '7. 结尾单独一行注明：本报告由本地模型生成，仅供参考。',
        '',
        '【账本数据】',
        f"统计月份：{ctx['month']}",
        f"本月收入：{cur['income']:.2f} 元；本月支出：{cur['expense']:.2f} 元；结余：{cur['balance']:.2f} 元；记账笔数：{cur['count']}",
        f"上月收入：{prev['income']:.2f} 元；上月支出：{prev['expense']:.2f} 元；上月结余：{prev['balance']:.2f} 元",
        f"账户总资产（借记卡与电子钱包余额）：{ctx['assets']:.2f} 元；信用卡欠款：{ctx['liabilities']:.2f} 元；净资产：{ctx['net_assets']:.2f} 元",
    ]
    if cur['income'] > 0:
        lines.append(f"本月结余率：{(cur['balance'] / cur['income'] * 100):.1f}%")
    lines.append('')
    lines.append('支出分类（按金额降序）：')
    if expense_cats:
        for c in expense_cats:
            lines.append(f"- {c['category']}：{c['amount']:.2f} 元，占支出 {c['amount'] / total_expense * 100:.1f}%")
    else:
        lines.append('- 本月无支出记录')
    lines.append('收入分类：')
    if income_cats:
        for c in income_cats:
            lines.append(f"- {c['category']}：{c['amount']:.2f} 元")
    else:
        lines.append('- 本月无收入记录')
    if ctx['top_expense_days']:
        lines.append('支出最高的日期：')
        for d in ctx['top_expense_days']:
            lines.append(f"- {d['tx_date']}：{d['amount']:.2f} 元")
    lines.append('')
    limit_cards = [a for a in ctx['accounts'] if a['monthly_limit'] > 0]
    if limit_cards:
        lines.append('设置了月消费上限的账户（“月限额”是本月最多可以花的上限，不是要花完的目标）：')
        for a in limit_cards:
            used = a['month_used']
            if used > a['monthly_limit']:
                state = f"已超限 {used - a['monthly_limit']:.2f} 元"
            else:
                state = f"剩余额度 {a['monthly_limit'] - used:.2f} 元"
            rate = used / a['monthly_limit'] * 100
            lines.append(f"- {a['bank']} · {a['card_name']}：月限额 {a['monthly_limit']:.2f} 元，"
                         f"本月已用 {used:.2f} 元（{rate:.0f}%），{state}")
    else:
        lines.append('所有账户均未设置月消费上限（不限额，无需讨论额度使用）。')
    active_used = len([a for a in ctx['accounts'] if a['month_used'] > 0])
    lines.append(f'本月有 {active_used} 个账户产生过交易记录（并非没有交易）；账户总资产 {ctx["assets"]:.2f} 元，'
                 f'信用卡欠款 {ctx["liabilities"]:.2f} 元，净资产 {ctx["net_assets"]:.2f} 元。')
    lines.append('')
    lines.append('请直接输出报告正文，不要复述这些数据清单。')
    return '\n'.join(lines)


def sse(event, payload):
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def ollama_config():
    base = os.environ.get('OLLAMA_BASE_URL', DEFAULT_OLLAMA_BASE).strip().rstrip('/') or DEFAULT_OLLAMA_BASE
    model = os.environ.get('OLLAMA_MODEL', DEFAULT_OLLAMA_MODEL).strip() or DEFAULT_OLLAMA_MODEL
    try:
        timeout = float(os.environ.get('OLLAMA_TIMEOUT', '180'))
    except ValueError:
        timeout = 180.0
    return base, model, timeout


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
    finally:
        conn.close()
    return jsonify(expense_categories=EXPENSE_CATEGORIES, income_categories=INCOME_CATEGORIES,
                   accounts=accounts, moods=MOODS,
                   channels=[{'value': k, 'label': v} for k, v in CHANNEL_LABELS.items()])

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
        p = parse_account_payload(d)
        cur = conn.execute(
            'INSERT INTO accounts(bank,card_name,card_number,card_type,debit_class,purpose,balance,balance_mode,'
            'credit_limit,credit_used,active,channel,channel_account,monthly_limit,sort_order) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,(SELECT COALESCE(MAX(sort_order),0)+1 FROM accounts))',
            (p['bank'], p['card_name'], p['card_number'], p['card_type'], p['debit_class'], p['purpose'],
             p['balance'], p['balance_mode'], p['credit_limit'], p['credit_used'], p['active'],
             p['channel'], p['channel_account'], p['monthly_limit']))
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
        p = parse_account_payload(d, dict(a))
        conn.execute(
            'UPDATE accounts SET bank=?,card_name=?,card_number=?,card_type=?,debit_class=?,purpose=?,balance=?,'
            'balance_mode=?,credit_limit=?,credit_used=?,active=?,channel=?,channel_account=?,monthly_limit=? WHERE id=?',
            (p['bank'], p['card_name'], p['card_number'], p['card_type'], p['debit_class'], p['purpose'],
             p['balance'], p['balance_mode'], p['credit_limit'], p['credit_used'], p['active'],
             p['channel'], p['channel_account'], p['monthly_limit'], aid))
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

@app.get('/api/transactions')
def get_transactions():
    conn = connect(); where = []; params = []
    try:
        day_arg = request.args.get('day') or request.args.get('date')
        month_arg = request.args.get('month')
        if day_arg:
            where.append('tx_date=?'); params.append(normalize_day(day_arg))
        elif month_arg:
            where.append('tx_date LIKE ?'); params.append(normalize_month(month_arg) + '%')
        for key, col in [('kind', 'kind'), ('category', 'category')]:
            val = request.args.get(key)
            if val:
                where.append(f'{col}=?'); params.append(val)
        search = request.args.get('search', '').strip()
        if search:
            where.append('(note LIKE ? OR category LIKE ?)'); params.extend([f'%{search}%'] * 2)
        sql = 'SELECT t.*,a.bank,a.card_name,a.card_type,a.channel FROM transactions t LEFT JOIN accounts a ON a.id=t.account_id'
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY tx_date DESC,id DESC'
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    except ValueError as e:
        return jsonify(error=str(e)), 400
    finally:
        conn.close()
    return jsonify(rows)

@app.post('/api/transactions')
def add_transaction():
    d = request.get_json(force=True); conn = connect()
    try:
        kind, amount, category, tx_date, note, account_id, mood, impulse = validate_transaction(d)
        tid = insert_transaction(conn, kind, amount, category, tx_date, note, account_id, mood, impulse)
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
        kind, amount, category, tx_date, note, account_id, mood, impulse = validate_transaction(d)
        account_name = '未指定账户'
        if account_id:
            a = conn.execute('SELECT bank,card_name FROM accounts WHERE id=?', (account_id,)).fetchone()
            if not a:
                raise ValueError('选择的账户不存在')
            account_name = f"{a['bank']} · {a['card_name']}"
        conn.execute('UPDATE transactions SET kind=?,amount=?,category=?,account=?,tx_date=?,note=?,account_id=?,effect_applied=0,mood=?,impulse=? WHERE id=?',
                     (kind, amount, category, account_name, tx_date, note, account_id, mood, impulse, tid))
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
        p = parse_challenge_payload(d)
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
        p = parse_challenge_payload(d, dict(row))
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


@app.get('/api/lab/animal')
def get_money_animal():
    conn = connect()
    try:
        return jsonify(money_animal_payload(conn))
    finally:
        conn.close()


@app.get('/api/lab/blindbox')
def get_blindbox():
    conn = connect()
    try:
        return jsonify(blindbox_payload(conn))
    finally:
        conn.close()


@app.post('/api/roast')
def roast():
    d = request.get_json(silent=True) or {}
    try:
        month = normalize_month(d.get('month'))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    conn = connect()
    try:
        prompt = build_roast_prompt(conn, month)
    finally:
        conn.close()

    base, model, timeout = ollama_config()
    payload = json.dumps({
        'model': model,
        'prompt': prompt,
        'stream': True,
        'keep_alive': '10m',
        'options': {'temperature': 0.75, 'num_predict': 700},
    }).encode('utf-8')

    def stream():
        yield sse('start', {'model': model, 'month': month, 'kind': 'roast', 'base_url': base})
        try:
            req = urllib.request.Request(base + '/api/generate', data=payload,
                                         headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                for raw in resp:
                    line = raw.decode('utf-8', 'ignore').strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if obj.get('error'):
                        yield sse('error', {'error': str(obj['error'])})
                        return
                    if obj.get('response'):
                        yield sse('delta', {'text': obj['response']})
                    if obj.get('done'):
                        break
            yield sse('done', {'model': model, 'month': month, 'kind': 'roast'})
        except urllib.error.HTTPError as e:
            hint = '模型可能尚未下载，请执行 ollama pull ' + model if e.code == 404 else ''
            yield sse('error', {'error': f'Ollama 返回错误 {e.code}。{hint}'.strip()})
        except urllib.error.URLError as e:
            yield sse('error', {'error': f'无法连接本地 Ollama（{base}）：{str(e.reason).rstrip("。")}。'})
        except Exception as e:
            yield sse('error', {'error': f'生成失败：{e}'})

    return Response(stream(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'})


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


@app.get('/api-docs')
def api_docs():
    return send_from_directory(os.path.join(APP_DIR, 'docs'), 'API.md',
                               mimetype='text/plain; charset=utf-8')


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
        sql = 'SELECT tx_date,kind,category,amount,account,note,mood,impulse FROM transactions'
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY tx_date,id'
        rows = conn.execute(sql, params).fetchall()
    except ValueError as e:
        return jsonify(error=str(e)), 400
    finally:
        conn.close()
    output = io.StringIO(); writer = csv.writer(output)
    writer.writerow(['日期','类型','分类','金额','账户','备注','心情','冲动消费'])
    for r in rows:
        mood = MOOD_MAP.get(r['mood'], {}).get('label', '')
        writer.writerow([r['tx_date'],'收入' if r['kind'] == 'income' else '支出',r['category'],
                         r['amount'],r['account'],r['note'],mood,'是' if r['impulse'] else ''])
    mem = io.BytesIO(output.getvalue().encode('utf-8-sig'))
    return send_file(mem, mimetype='text/csv', as_attachment=True, download_name='个人账单.csv')

@app.get('/api/ollama/status')
def ollama_status():
    base, model, _ = ollama_config()
    try:
        req = urllib.request.Request(base + '/api/tags', headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode('utf-8') or '{}')
        models = [m.get('name', '') for m in data.get('models', [])]
        ready = any(m == model or m.split(':')[0] == model for m in models) if models else False
        return jsonify(ok=True, base_url=base, model=model, models=models[:20], model_ready=ready)
    except Exception as e:
        return jsonify(ok=False, base_url=base, model=model, error=f'无法连接 Ollama：{str(e).rstrip("。")}')

@app.post('/api/report')
def generate_report():
    d = request.get_json(silent=True) or {}
    try:
        p = normalize_period(d)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    conn = connect()
    try:
        ctx = report_context(conn, p['month'], p['day'] or None)
    finally:
        conn.close()

    base, model, timeout = ollama_config()
    prompt = build_report_prompt(ctx)
    payload = json.dumps({
        'model': model,
        'prompt': prompt,
        'stream': True,
        # 让模型在内存中保留 10 分钟，避免重复生成时反复加载（冷启动约 5 秒）
        'keep_alive': '10m',
        'options': {'temperature': 0.25, 'num_predict': 900},
    }).encode('utf-8')

    def stream():
        yield sse('start', {'model': model, 'period': p['period'], 'label': p['label'],
                            'month': p['month'], 'day': p['day'], 'base_url': base})
        try:
            req = urllib.request.Request(base + '/api/generate', data=payload,
                                         headers={'Content-Type': 'application/json'})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                for raw in resp:
                    line = raw.decode('utf-8', 'ignore').strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if obj.get('error'):
                        yield sse('error', {'error': str(obj['error'])})
                        return
                    if obj.get('response'):
                        yield sse('delta', {'text': obj['response']})
                    if obj.get('done'):
                        break
            yield sse('done', {'model': model, 'period': p['period'], 'label': p['label'],
                               'month': p['month'], 'day': p['day']})
        except urllib.error.HTTPError as e:
            detail = ''
            try:
                detail = e.read().decode('utf-8', 'ignore')[:300]
            except Exception:
                pass
            hint = '模型可能尚未下载，请执行 ollama pull ' + model if e.code == 404 else ''
            yield sse('error', {'error': f'Ollama 返回错误 {e.code}。{detail} {hint}'.strip()})
        except urllib.error.URLError as e:
            yield sse('error', {'error': f'无法连接本地 Ollama（{base}）：{str(e.reason).rstrip("。")}。请确认 ollama serve 已启动，并检查 OLLAMA_BASE_URL。'})
        except Exception as e:
            yield sse('error', {'error': f'生成失败：{e}'})

    return Response(stream(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no', 'Connection': 'keep-alive'})

@app.errorhandler(413)
def too_large(_e):
    return jsonify(error='文件过大：封面图不能超过 5MB，备份文件不能超过 64MB'), 413

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5009, debug=True, use_reloader=True)
