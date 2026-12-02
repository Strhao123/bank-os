import os, sqlite3, csv, io
from datetime import date, datetime
from flask import Flask, request, jsonify, render_template, send_file

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get('DATA_DIR', os.path.join(APP_DIR, 'data'))
DB_PATH = os.path.join(DATA_DIR, 'ledger.db')
os.makedirs(DATA_DIR, exist_ok=True)
app = Flask(__name__)
EXPENSE_CATEGORIES = ['餐饮','交通','购物','居家','娱乐','医疗','教育','人情','其他']
INCOME_CATEGORIES = ['工资','奖金','兼职','投资收入','退款','其他']


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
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
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    conn.execute('''CREATE TABLE IF NOT EXISTS transfers (
        id INTEGER PRIMARY KEY AUTOINCREMENT, from_account_id INTEGER, to_account_id INTEGER,
        amount REAL NOT NULL, transfer_type TEXT NOT NULL DEFAULT 'transfer',
        tx_date TEXT NOT NULL, note TEXT DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    # Add new columns safely to legacy transactions table
    columns = {r['name'] for r in conn.execute('PRAGMA table_info(transactions)').fetchall()}
    for name, decl in [('account_id','INTEGER'),('effect_applied','INTEGER NOT NULL DEFAULT 0')]:
        if name not in columns:
            conn.execute(f'ALTER TABLE transactions ADD COLUMN {name} {decl}')
    # Safe migration: add optional card number column to existing database
    account_columns = {r['name'] for r in conn.execute('PRAGMA table_info(accounts)').fetchall()}
    if 'card_number' not in account_columns:
        conn.execute('ALTER TABLE accounts ADD COLUMN card_number TEXT DEFAULT \'\'')
    conn.commit()
    return conn


def rowdict(row):
    return dict(row) if row else None


def all_accounts(conn, active_only=False):
    sql = 'SELECT * FROM accounts' + (' WHERE active=1' if active_only else '') + ' ORDER BY id DESC'
    return [dict(r) for r in conn.execute(sql).fetchall()]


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
    try: datetime.strptime(tx_date, '%Y-%m-%d')
    except Exception: raise ValueError('日期格式应为 YYYY-MM-DD')
    note = str(data.get('note','')).strip()[:500]
    account_id = data.get('account_id') or None
    account_id = int(account_id) if account_id else None
    return kind, amount, category, tx_date, note, account_id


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
@app.route('/imports')
def imports_page(): return render_template('imports.html')

@app.get('/api/meta')
def meta():
    return jsonify(expense_categories=EXPENSE_CATEGORIES, income_categories=INCOME_CATEGORIES, accounts=all_accounts(connect(), True))

@app.get('/api/accounts')
def get_accounts():
    conn=connect(); rows=all_accounts(conn); conn.close(); return jsonify(rows)

@app.post('/api/accounts')
def create_account():
    d=request.get_json(force=True); conn=connect()
    try:
        bank=str(d.get('bank','')).strip(); name=str(d.get('card_name','')).strip()
        card_type=d.get('card_type','debit'); mode=d.get('balance_mode','auto')
        if not bank or not name: raise ValueError('银行名称和账户名称不能为空')
        if card_type not in ('debit','credit'): raise ValueError('账户类型不正确')
        if mode not in ('auto','manual'): raise ValueError('余额管理方式不正确')
        balance=float(d.get('balance',0) or 0); limit=float(d.get('credit_limit',0) or 0); used=float(d.get('credit_used',0) or 0)
        if card_type=='debit': limit=0; used=0
        card_number=''.join(ch for ch in str(d.get('card_number','')) if ch.isdigit())
        if len(card_number)>19: raise ValueError('银行卡号最多19位数字')
        conn.execute('INSERT INTO accounts(bank,card_name,card_number,card_type,debit_class,purpose,balance,balance_mode,credit_limit,credit_used,active) VALUES(?,?,?,?,?,?,?,?,?,?,1)', (bank,name,card_number,card_type,d.get('debit_class','I类卡'),d.get('purpose',''),balance,mode,limit,used))
        conn.commit(); return jsonify(ok=True)
    except Exception as e: return jsonify(error=str(e)),400
    finally: conn.close()

@app.put('/api/accounts/<int:aid>')
def update_account(aid):
    d=request.get_json(force=True); conn=connect()
    try:
        a=conn.execute('SELECT * FROM accounts WHERE id=?',(aid,)).fetchone()
        if not a: raise ValueError('账户不存在')
        bank=str(d.get('bank',a['bank'])).strip(); name=str(d.get('card_name',a['card_name'])).strip()
        card_type=d.get('card_type',a['card_type']); mode=d.get('balance_mode',a['balance_mode'])
        if not bank or not name: raise ValueError('银行名称和账户名称不能为空')
        if card_type not in ('debit','credit') or mode not in ('auto','manual'): raise ValueError('设置不正确')
        card_number=''.join(ch for ch in str(d.get('card_number',a['card_number'] or '')) if ch.isdigit())
        if len(card_number)>19: raise ValueError('银行卡号最多19位数字')
        conn.execute('UPDATE accounts SET bank=?,card_name=?,card_number=?,card_type=?,debit_class=?,purpose=?,balance=?,balance_mode=?,credit_limit=?,credit_used=?,active=? WHERE id=?',
            (bank,name,card_number,card_type,d.get('debit_class',a['debit_class']),d.get('purpose',a['purpose']),float(d.get('balance',a['balance'])),mode,float(d.get('credit_limit',a['credit_limit'])),float(d.get('credit_used',a['credit_used'])),int(d.get('active',a['active'])),aid))
        conn.commit(); return jsonify(ok=True)
    except Exception as e: return jsonify(error=str(e)),400
    finally: conn.close()

@app.delete('/api/accounts/<int:aid>')
def delete_account(aid):
    conn=connect()
    try:
        linked=conn.execute('SELECT COUNT(*) FROM transactions WHERE account_id=?',(aid,)).fetchone()[0]
        linked_transfers=conn.execute('SELECT COUNT(*) FROM transfers WHERE from_account_id=? OR to_account_id=?',(aid,aid)).fetchone()[0]
        if linked or linked_transfers: raise ValueError('此账户已有账单或转账记录，请改为停用账户，避免历史数据失去关联')
        conn.execute('DELETE FROM accounts WHERE id=?',(aid,)); conn.commit(); return jsonify(ok=True)
    except Exception as e: return jsonify(error=str(e)),400
    finally: conn.close()

@app.post('/api/accounts/<int:aid>/adjust')
def adjust_account(aid):
    d=request.get_json(force=True); conn=connect()
    try:
        a=conn.execute('SELECT * FROM accounts WHERE id=?',(aid,)).fetchone()
        if not a: raise ValueError('账户不存在')
        if a['card_type']=='credit':
            conn.execute('UPDATE accounts SET credit_used=? WHERE id=?',(max(0,float(d.get('credit_used',0))),aid))
        else:
            conn.execute('UPDATE accounts SET balance=? WHERE id=?',(float(d.get('balance',0)),aid))
        conn.commit(); return jsonify(ok=True)
    except Exception as e: return jsonify(error=str(e)),400
    finally: conn.close()

@app.get('/api/transactions')
def get_transactions():
    conn=connect(); where=[]; params=[]
    for key, col in [('month','tx_date'),('kind','kind'),('category','category')]:
        val=request.args.get(key)
        if val: where.append(f"{col} LIKE ?" if key=='month' else f'{col}=?'); params.append(val+'%' if key=='month' else val)
    search=request.args.get('search','').strip()
    if search: where.append('(note LIKE ? OR category LIKE ?)'); params.extend([f'%{search}%']*2)
    sql='SELECT t.*,a.bank,a.card_name,a.card_type FROM transactions t LEFT JOIN accounts a ON a.id=t.account_id'
    if where: sql+=' WHERE '+' AND '.join(where)
    sql+=' ORDER BY tx_date DESC,id DESC'
    rows=[dict(r) for r in conn.execute(sql,params).fetchall()]; conn.close(); return jsonify(rows)

@app.post('/api/transactions')
def add_transaction():
    d=request.get_json(force=True); conn=connect()
    try:
        kind,amount,category,tx_date,note,account_id=validate_transaction(d)
        if account_id and not conn.execute('SELECT id FROM accounts WHERE id=?',(account_id,)).fetchone(): raise ValueError('选择的账户不存在')
        account_name='未指定账户'
        if account_id:
            a=conn.execute('SELECT bank,card_name FROM accounts WHERE id=?',(account_id,)).fetchone(); account_name=f"{a['bank']} · {a['card_name']}"
        cur=conn.execute('INSERT INTO transactions(kind,amount,category,account,tx_date,note,account_id,effect_applied) VALUES(?,?,?,?,?,?,?,0)',(kind,amount,category,account_name,tx_date,note,account_id))
        tid=cur.lastrowid; tx=conn.execute('SELECT * FROM transactions WHERE id=?',(tid,)).fetchone(); tx_effect_apply(conn,tx)
        conn.commit(); return jsonify(ok=True,id=tid)
    except Exception as e: conn.rollback(); return jsonify(error=str(e)),400
    finally: conn.close()

@app.put('/api/transactions/<int:tid>')
def edit_transaction(tid):
    d=request.get_json(force=True); conn=connect()
    try:
        old=conn.execute('SELECT * FROM transactions WHERE id=?',(tid,)).fetchone()
        if not old: raise ValueError('账单不存在')
        tx_effect_reverse(conn,old)
        kind,amount,category,tx_date,note,account_id=validate_transaction(d)
        account_name='未指定账户'
        if account_id:
            a=conn.execute('SELECT bank,card_name FROM accounts WHERE id=?',(account_id,)).fetchone()
            if not a: raise ValueError('选择的账户不存在')
            account_name=f"{a['bank']} · {a['card_name']}"
        conn.execute('UPDATE transactions SET kind=?,amount=?,category=?,account=?,tx_date=?,note=?,account_id=?,effect_applied=0 WHERE id=?',(kind,amount,category,account_name,tx_date,note,account_id,tid))
        tx=conn.execute('SELECT * FROM transactions WHERE id=?',(tid,)).fetchone(); tx_effect_apply(conn,tx)
        conn.commit(); return jsonify(ok=True)
    except Exception as e: conn.rollback(); return jsonify(error=str(e)),400
    finally: conn.close()

@app.delete('/api/transactions/<int:tid>')
def delete_transaction(tid):
    conn=connect()
    try:
        tx=conn.execute('SELECT * FROM transactions WHERE id=?',(tid,)).fetchone()
        if not tx: raise ValueError('账单不存在')
        tx_effect_reverse(conn,tx); conn.execute('DELETE FROM transactions WHERE id=?',(tid,)); conn.commit(); return jsonify(ok=True)
    except Exception as e: conn.rollback(); return jsonify(error=str(e)),400
    finally: conn.close()

@app.get('/api/transfers')
def get_transfers():
    conn=connect(); rows=conn.execute('''SELECT t.*,fa.bank AS from_bank,fa.card_name AS from_name,fa.card_type AS from_type,
        ta.bank AS to_bank,ta.card_name AS to_name,ta.card_type AS to_type FROM transfers t
        LEFT JOIN accounts fa ON fa.id=t.from_account_id LEFT JOIN accounts ta ON ta.id=t.to_account_id ORDER BY t.tx_date DESC,t.id DESC''').fetchall()
    result=[dict(r) for r in rows]; conn.close(); return jsonify(result)

@app.post('/api/transfers')
def add_transfer():
    d=request.get_json(force=True); conn=connect()
    try:
        src=int(d.get('from_account_id') or 0); dst=int(d.get('to_account_id') or 0); amount=round(float(d.get('amount') or 0),2)
        if not src or not dst or src==dst: raise ValueError('请选择不同的转出和转入账户')
        if amount<=0: raise ValueError('金额必须大于0')
        fa=conn.execute('SELECT * FROM accounts WHERE id=?',(src,)).fetchone(); ta=conn.execute('SELECT * FROM accounts WHERE id=?',(dst,)).fetchone()
        if not fa or not ta: raise ValueError('账户不存在')
        if fa['card_type']=='credit': raise ValueError('暂不支持从信用卡转出，请选择借记卡作为转出账户')
        typ='repayment' if ta['card_type']=='credit' else 'transfer'
        conn.execute('INSERT INTO transfers(from_account_id,to_account_id,amount,transfer_type,tx_date,note) VALUES(?,?,?,?,?,?)',(src,dst,amount,typ,d.get('tx_date',date.today().isoformat()),str(d.get('note',''))[:500]))
        if fa['balance_mode']=='auto': conn.execute('UPDATE accounts SET balance=balance-? WHERE id=?',(amount,src))
        if ta['balance_mode']=='auto':
            if ta['card_type']=='credit': conn.execute('UPDATE accounts SET credit_used=MAX(0,credit_used-?) WHERE id=?',(amount,dst))
            else: conn.execute('UPDATE accounts SET balance=balance+? WHERE id=?',(amount,dst))
        conn.commit(); return jsonify(ok=True)
    except Exception as e: conn.rollback(); return jsonify(error=str(e)),400
    finally: conn.close()

@app.delete('/api/transfers/<int:transfer_id>')
def delete_transfer(transfer_id):
    conn=connect()
    try:
        t=conn.execute('SELECT * FROM transfers WHERE id=?',(transfer_id,)).fetchone()
        if not t: raise ValueError('转账记录不存在')
        src=conn.execute('SELECT * FROM accounts WHERE id=?',(t['from_account_id'],)).fetchone()
        dst=conn.execute('SELECT * FROM accounts WHERE id=?',(t['to_account_id'],)).fetchone()
        amount=t['amount']
        # Undo original transfer effects using the current auto/manual mode.
        if src and src['balance_mode']=='auto' and src['card_type']=='debit':
            conn.execute('UPDATE accounts SET balance=balance+? WHERE id=?',(amount,src['id']))
        if dst and dst['balance_mode']=='auto':
            if dst['card_type']=='credit':
                conn.execute('UPDATE accounts SET credit_used=credit_used+? WHERE id=?',(amount,dst['id']))
            else:
                conn.execute('UPDATE accounts SET balance=balance-? WHERE id=?',(amount,dst['id']))
        conn.execute('DELETE FROM transfers WHERE id=?',(transfer_id,)); conn.commit(); return jsonify(ok=True)
    except Exception as e: conn.rollback(); return jsonify(error=str(e)),400
    finally: conn.close()


@app.get('/api/stats')
def stats():
    month=request.args.get('month',date.today().strftime('%Y-%m')); conn=connect()
    totals=conn.execute("SELECT COALESCE(SUM(CASE WHEN kind='income' THEN amount END),0) income,COALESCE(SUM(CASE WHEN kind='expense' THEN amount END),0) expense,COUNT(*) count FROM transactions WHERE tx_date LIKE ?",(month+'%',)).fetchone()
    cats=conn.execute("SELECT kind,category,SUM(amount) amount FROM transactions WHERE tx_date LIKE ? GROUP BY kind,category ORDER BY amount DESC",(month+'%',)).fetchall()
    daily=conn.execute("SELECT tx_date,SUM(CASE WHEN kind='income' THEN amount ELSE 0 END) income,SUM(CASE WHEN kind='expense' THEN amount ELSE 0 END) expense FROM transactions WHERE tx_date LIKE ? GROUP BY tx_date ORDER BY tx_date",(month+'%',)).fetchall()
    accounts=all_accounts(conn)
    debit_assets=sum(a['balance'] for a in accounts if a['card_type']=='debit')
    credit_liability=sum(a['credit_used'] for a in accounts if a['card_type']=='credit')
    result=dict(totals); result['balance']=result['income']-result['expense']; result['categories']=[dict(r) for r in cats]; result['daily']=[dict(r) for r in daily]
    result['assets']=debit_assets; result['liabilities']=credit_liability; result['net_assets']=debit_assets-credit_liability
    conn.close(); return jsonify(result)

@app.get('/api/export')
def export_csv():
    conn=connect(); rows=conn.execute('SELECT tx_date,kind,category,amount,account,note FROM transactions ORDER BY tx_date,id').fetchall(); conn.close()
    output=io.StringIO(); writer=csv.writer(output); writer.writerow(['日期','类型','分类','金额','账户','备注'])
    for r in rows: writer.writerow([r['tx_date'],'收入' if r['kind']=='income' else '支出',r['category'],r['amount'],r['account'],r['note']])
    mem=io.BytesIO(output.getvalue().encode('utf-8-sig')); return send_file(mem,mimetype='text/csv',as_attachment=True,download_name='个人账单.csv')

@app.post('/api/import')
def import_csv():
    file=request.files.get('file')
    if not file: return jsonify(error='请选择CSV文件'),400
    try:
        raw=file.stream.read().decode('utf-8-sig'); reader=csv.DictReader(io.StringIO(raw)); conn=connect(); count=0
        for row in reader:
            # Flexible column mapping for simple exported CSVs
            d={str(k).strip():v for k,v in row.items() if k is not None}
            datev=d.get('日期') or d.get('date') or d.get('tx_date') or date.today().isoformat()
            kindv=d.get('类型') or d.get('kind') or '支出'; kind='income' if str(kindv).lower() in ('收入','income') else 'expense'
            amountv=d.get('金额') or d.get('amount') or '0'; cat=d.get('分类') or d.get('category') or '其他'; note=d.get('备注') or d.get('note') or ''
            amount=float(str(amountv).replace(',','').replace('￥','').replace('¥','').strip())
            if amount<=0: continue
            try: datetime.strptime(datev,'%Y-%m-%d')
            except: continue
            conn.execute('INSERT INTO transactions(kind,amount,category,account,tx_date,note,account_id,effect_applied) VALUES(?,?,?,?,?,?,NULL,0)',(kind,amount,cat,'导入账单',datev,note)); count+=1
        conn.commit(); conn.close(); return jsonify(ok=True,count=count)
    except Exception as e: return jsonify(error=f'导入失败：{e}'),400

if __name__=='__main__':
    app.run(host='0.0.0.0', port=5009, debug=True, use_reloader=True)
