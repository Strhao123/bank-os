import base64
import io
import os
import sys
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PNG_1PX = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
)


class AccountApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ['DATA_DIR'] = cls.tmp.name
        sys.modules.pop('app', None)
        import app as app_module
        cls.m = app_module
        cls.m.DB_PATH = os.path.join(cls.tmp.name, 'test.db')
        cls.m.COVER_DIR = os.path.join(cls.tmp.name, 'covers')
        os.makedirs(cls.m.COVER_DIR, exist_ok=True)
        cls.m.app.config['TESTING'] = True
        cls.m.APP_PASSWORD = '123456'
        cls.client = cls.m.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        # 大多数用例验证业务接口，直接注入已解锁会话；鉴权用例使用独立匿名客户端。
        with self.client.session_transaction() as sess:
            sess['auth_token'] = self.m.AUTH_TOKEN
        conn = self.m.connect()
        conn.execute('DELETE FROM transactions')
        conn.execute('DELETE FROM accounts')
        conn.execute('DELETE FROM transfers')
        conn.execute('DELETE FROM cooling_items')
        conn.execute('DELETE FROM time_capsules')
        conn.execute('DELETE FROM spending_challenges')
        conn.commit()
        conn.close()

    def default_category_id(self):
        conn = self.m.connect()
        row = conn.execute('SELECT id FROM categories ORDER BY sort_order, id LIMIT 1').fetchone()
        conn.close()
        self.assertIsNotNone(row, '分类表应有默认分类')
        return row['id']

    def create_account(self, **overrides):
        payload = {'bank': '招商银行', 'card_name': '日常卡', 'card_type': 'debit',
                   'channel': 'bank', 'active': 1,
                   'category_id': self.default_category_id()}
        payload.update(overrides)
        res = self.client.post('/api/accounts', json=payload)
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()['id']

    def get_account(self, aid):
        rows = self.client.get('/api/accounts').get_json()
        return next(a for a in rows if a['id'] == aid)

    def add_expense(self, account_id, amount, tx_date=None, mood='', impulse=0, category='餐饮'):
        res = self.client.post('/api/transactions', json={
            'kind': 'expense', 'amount': amount, 'category': category,
            'account_id': account_id, 'tx_date': tx_date or date.today().isoformat(),
            'mood': mood, 'impulse': impulse,
        })
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()['id']

    # ---------- 第 5 题：启用/禁用状态 ----------
    def test_create_disabled_account_stays_disabled(self):
        aid = self.create_account(active=0)
        self.assertEqual(self.get_account(aid)['active'], 0)

    def test_create_defaults_to_enabled(self):
        res = self.client.post('/api/accounts', json={
            'bank': '工商银行', 'card_name': '工资卡',
            'category_id': self.default_category_id()})
        self.assertEqual(res.status_code, 200, res.get_json())
        aid = res.get_json()['id']
        self.assertEqual(self.get_account(aid)['active'], 1)

    def test_create_returns_requested_active_state(self):
        res = self.client.post('/api/accounts', json={
            'bank': '建设银行', 'card_name': '储蓄卡', 'active': 0,
            'category_id': self.default_category_id()})
        self.assertEqual(res.get_json()['active'], 0)

    def test_update_active_flag(self):
        aid = self.create_account(active=1)
        res = self.client.put(f'/api/accounts/{aid}', json={'active': 0})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(self.get_account(aid)['active'], 0)
        self.client.put(f'/api/accounts/{aid}', json={'active': 1})
        self.assertEqual(self.get_account(aid)['active'], 1)

    def test_invalid_active_value_rejected(self):
        res = self.client.post('/api/accounts', json={
            'bank': '中国银行', 'card_name': '测试', 'active': 'maybe',
            'category_id': self.default_category_id()})
        self.assertEqual(res.status_code, 400)
        self.assertIn('启用状态', res.get_json()['error'])

    # ---------- 第 3 题：月度限额与用量 ----------
    def test_monthly_limit_usage_and_remaining(self):
        aid = self.create_account(monthly_limit=1000)
        self.add_expense(aid, 300)
        account = self.get_account(aid)
        self.assertAlmostEqual(account['monthly_limit'], 1000)
        self.assertAlmostEqual(account['month_used'], 300)
        self.assertAlmostEqual(account['month_remaining'], 700)
        self.assertAlmostEqual(account['month_percent'], 30.0)
        self.assertFalse(account['month_over'])

    def test_monthly_limit_overrun_clamps_remaining(self):
        aid = self.create_account(monthly_limit=1000)
        self.add_expense(aid, 700)
        self.add_expense(aid, 500)
        account = self.get_account(aid)
        self.assertAlmostEqual(account['month_used'], 1200)
        self.assertAlmostEqual(account['month_remaining'], 0)
        self.assertTrue(account['month_over'])
        self.assertGreater(account['month_percent'], 100)

    def test_unlimited_account_has_no_remaining(self):
        aid = self.create_account(monthly_limit=0)
        self.add_expense(aid, 88)
        account = self.get_account(aid)
        self.assertIsNone(account['month_remaining'])
        self.assertIsNone(account['month_percent'])
        self.assertAlmostEqual(account['month_used'], 88)

    def test_usage_only_counts_selected_month(self):
        aid = self.create_account(monthly_limit=1000)
        last_month = datetime.now().replace(day=1)
        last_month = (last_month.replace(year=last_month.year - 1) if last_month.month == 1
                      else last_month.replace(month=last_month.month - 1))
        self.add_expense(aid, 400, tx_date=last_month.strftime('%Y-%m-%d'))
        self.assertAlmostEqual(self.get_account(aid)['month_used'], 0)
        month = date.today().strftime('%Y-%m')
        rows = self.client.get(f'/api/accounts?month={month}').get_json()
        self.assertAlmostEqual(next(a for a in rows if a['id'] == aid)['month_used'], 0)

    def test_negative_monthly_limit_rejected(self):
        res = self.client.post('/api/accounts', json={
            'bank': '农业银行', 'card_name': '测试', 'monthly_limit': -1,
            'category_id': self.default_category_id()})
        self.assertEqual(res.status_code, 400)

    # ---------- 第 2 题：微信 / 支付宝渠道 ----------
    def test_wechat_wallet_normalized_as_debit(self):
        aid = self.create_account(channel='wechat', card_type='credit',
                                  credit_limit=5000, credit_used=200, bank='微信')
        account = self.get_account(aid)
        self.assertEqual(account['channel'], 'wechat')
        self.assertEqual(account['channel_label'], '微信')
        self.assertEqual(account['card_type'], 'debit')
        self.assertAlmostEqual(account['credit_limit'], 0)
        self.assertAlmostEqual(account['credit_used'], 0)

    def test_alipay_account_identifier_and_legacy_rows(self):
        aid = self.create_account(channel='alipay', bank='支付宝',
                                  channel_account='me@example.com')
        account = self.get_account(aid)
        self.assertEqual(account['channel_account'], 'me@example.com')
        self.assertEqual(account['card_number'], '')
        # 历史数据缺省 channel 时按银行卡处理
        conn = self.m.connect()
        cur = conn.execute("INSERT INTO accounts(bank,card_name,card_type) VALUES('旧银行','旧账户','debit')")
        legacy_id = cur.lastrowid
        conn.commit()
        conn.close()
        legacy = self.get_account(legacy_id)
        self.assertEqual(legacy['channel'], 'bank')
        self.assertAlmostEqual(legacy['monthly_limit'], 0)
        self.assertEqual(legacy['cover_url'], '')

    def test_invalid_channel_rejected(self):
        res = self.client.post('/api/accounts', json={
            'bank': '某银行', 'card_name': '测试', 'channel': 'paypal',
            'category_id': self.default_category_id()})
        self.assertEqual(res.status_code, 400)

    # ---------- 第 4 题：封面图 ----------
    def upload_cover(self, aid, filename='cover.png', blob=PNG_1PX):
        return self.client.post(
            f'/api/accounts/{aid}/cover',
            data={'file': (io.BytesIO(blob), filename)},
            content_type='multipart/form-data')

    def test_upload_replace_and_remove_cover(self):
        aid = self.create_account()
        res = self.upload_cover(aid)
        self.assertEqual(res.status_code, 200, res.get_json())
        cover_url = res.get_json()['cover_url']
        self.assertTrue(cover_url.startswith('/static/uploads/covers/'))

        filename = cover_url.rsplit('/', 1)[-1]
        path = os.path.join(self.m.COVER_DIR, filename)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(self.get_account(aid)['cover_url'], cover_url)

        res = self.upload_cover(aid, 'new.png')
        self.assertEqual(res.status_code, 200)
        self.assertFalse(os.path.isfile(path), '替换封面时应删除旧文件')
        new_url = self.get_account(aid)['cover_url']
        self.assertNotEqual(new_url, cover_url)

        res = self.client.delete(f'/api/accounts/{aid}/cover')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.get_account(aid)['cover_url'], '')
        self.assertFalse(os.path.isfile(os.path.join(self.m.COVER_DIR, new_url.rsplit('/', 1)[-1])))

    def test_upload_cover_rejects_non_image_extension(self):
        aid = self.create_account()
        res = self.upload_cover(aid, 'note.txt', b'hello')
        self.assertEqual(res.status_code, 400)
        self.assertIn('格式', res.get_json()['error'])
        self.assertEqual(self.get_account(aid)['cover_url'], '')

    def test_upload_cover_rejects_oversized_file(self):
        aid = self.create_account()
        res = self.upload_cover(aid, 'big.png', b'x' * (5 * 1024 * 1024 + 1))
        self.assertEqual(res.status_code, 400)
        self.assertIn('5MB', res.get_json()['error'])

    # ---------- 卡片排序 ----------
    def test_reorder_rewrites_sort_order(self):
        a = self.create_account(card_name='A')
        b = self.create_account(card_name='B')
        c = self.create_account(card_name='C')
        self.assertEqual([x['id'] for x in self.client.get('/api/accounts').get_json()], [a, b, c])

        res = self.client.post('/api/accounts/reorder', json={'ids': [c, a, b]})
        self.assertEqual(res.status_code, 200, res.get_json())
        rows = self.client.get('/api/accounts').get_json()
        self.assertEqual([x['id'] for x in rows], [c, a, b])
        self.assertEqual([x['sort_order'] for x in rows], [1, 2, 3])

    def test_reorder_rejects_unknown_and_duplicate_ids(self):
        a = self.create_account(card_name='A')
        res = self.client.post('/api/accounts/reorder', json={'ids': [a, 9999]})
        self.assertEqual(res.status_code, 400)
        res = self.client.post('/api/accounts/reorder', json={'ids': [a, a]})
        self.assertEqual(res.status_code, 400)
        res = self.client.post('/api/accounts/reorder', json={'ids': []})
        self.assertEqual(res.status_code, 400)

    def test_new_account_appended_to_end(self):
        a = self.create_account(card_name='A')
        b = self.create_account(card_name='B')
        self.client.post('/api/accounts/reorder', json={'ids': [b, a]})
        c = self.create_account(card_name='C')
        rows = self.client.get('/api/accounts').get_json()
        self.assertEqual([x['id'] for x in rows], [b, a, c])

    # ---------- 机构分组排序 ----------
    def test_group_order_roundtrip(self):
        self.assertEqual(self.client.get('/api/group-order').get_json()['order'], [])
        res = self.client.post('/api/group-order', json={'names': ['招商银行', '工商银行', '微信']})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(self.client.get('/api/group-order').get_json()['order'],
                         ['招商银行', '工商银行', '微信'])
        # 再次提交等同于覆盖，不会累积旧记录
        self.client.post('/api/group-order', json={'names': ['微信', '招商银行', '工商银行']})
        self.assertEqual(self.client.get('/api/group-order').get_json()['order'],
                         ['微信', '招商银行', '工商银行'])

    def test_group_order_rejects_duplicate_and_blank(self):
        res = self.client.post('/api/group-order', json={'names': ['工商银行', '工商银行']})
        self.assertEqual(res.status_code, 400)
        res = self.client.post('/api/group-order', json={'names': ['工商银行', '  ']})
        self.assertEqual(res.status_code, 400)
        res = self.client.post('/api/group-order', json={'names': '工商银行'})
        self.assertEqual(res.status_code, 400)

    # ---------- 第 6 题：导入功能已移除 ----------
    def test_import_feature_removed(self):
        self.assertEqual(self.client.get('/imports').status_code, 404)
        self.assertEqual(self.client.post('/api/import').status_code, 404)

    # ---------- 第 7 题：报告 Prompt 聚合 ----------
    def test_report_prompt_aggregates_ledger_data(self):
        aid = self.create_account(monthly_limit=800)
        self.add_expense(aid, 120)
        conn = self.m.connect()
        try:
            ctx = self.m.report_context(conn, date.today().strftime('%Y-%m'))
        finally:
            conn.close()
        prompt = self.m.build_report_prompt(ctx)
        self.assertIn('统计月份', prompt)
        self.assertIn('餐饮', prompt)
        self.assertIn('月限额 800.00', prompt)
        self.assertIn('120.00', prompt)

    # ---------- 按日查看：账单 / 统计 / 报告 ----------
    def test_transactions_filter_by_day(self):
        today = date.today()
        yesterday = today - timedelta(days=1)
        self.add_expense(None, 10, today.isoformat())
        self.add_expense(None, 20, yesterday.isoformat())
        data = self.client.get(f'/api/transactions?day={today.isoformat()}').get_json()
        self.assertEqual(len(data['items']), 1)
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['items'][0]['tx_date'], today.isoformat())
        self.assertAlmostEqual(data['items'][0]['amount'], 10)

    def test_stats_day_view_filters_totals_and_categories(self):
        today = date.today()
        yesterday = today - timedelta(days=1)
        self.add_expense(None, 100, today.isoformat())
        self.add_expense(None, 30, today.isoformat())
        self.add_expense(None, 999, yesterday.isoformat())
        res = self.client.get(f'/api/stats?period=day&day={today.isoformat()}')
        self.assertEqual(res.status_code, 200, res.get_json())
        data = res.get_json()
        self.assertEqual(data['period'], 'day')
        self.assertEqual(data['label'], today.isoformat())
        self.assertEqual(data['day'], today.isoformat())
        self.assertEqual(data['previous_label'], yesterday.isoformat())
        self.assertAlmostEqual(data['expense'], 130)
        self.assertAlmostEqual(data['income'], 0)
        self.assertAlmostEqual(data['balance'], -130)
        self.assertEqual(data['count'], 2)
        self.assertAlmostEqual(data['previous']['expense'], 999)
        self.assertAlmostEqual(sum(c['amount'] for c in data['categories']), 130)

    def test_stats_day_inferred_without_period(self):
        today = date.today().isoformat()
        self.add_expense(None, 66, today)
        data = self.client.get(f'/api/stats?day={today}').get_json()
        self.assertEqual(data['period'], 'day')
        self.assertAlmostEqual(data['expense'], 66)

    def test_stats_month_view_remains_compatible(self):
        month = date.today().strftime('%Y-%m')
        self.add_expense(None, 66, date.today().isoformat())
        data = self.client.get(f'/api/stats?month={month}').get_json()
        self.assertEqual(data['period'], 'month')
        self.assertEqual(data['month'], month)
        self.assertAlmostEqual(data['expense'], 66)

    def test_invalid_day_rejected(self):
        res = self.client.get('/api/stats?period=day&day=2026-13-99')
        self.assertEqual(res.status_code, 400)
        self.assertIn('日期', res.get_json()['error'])
        res = self.client.get('/api/transactions?day=not-a-date')
        self.assertEqual(res.status_code, 400)
        self.assertIn('日期', res.get_json()['error'])

    def test_day_report_prompt_uses_day_scope(self):
        aid = self.create_account(monthly_limit=800)
        today = date.today().isoformat()
        self.add_expense(aid, 120, today)
        conn = self.m.connect()
        try:
            ctx = self.m.report_context(conn, None, day=today)
        finally:
            conn.close()
        prompt = self.m.build_report_prompt(ctx)
        self.assertEqual(ctx['period'], 'day')
        self.assertIn('统计日期', prompt)
        self.assertIn('## 当日概览', prompt)
        self.assertIn('## 后续建议', prompt)
        self.assertIn('120.00', prompt)
        self.assertIn('月限额 800.00', prompt)
        self.assertNotIn('统计月份', prompt)

    def test_export_can_filter_by_day(self):
        today = date.today()
        yesterday = today - timedelta(days=1)
        self.add_expense(None, 10, today.isoformat())
        self.add_expense(None, 20, yesterday.isoformat())
        res = self.client.get(f'/api/export?day={today.isoformat()}')
        self.assertEqual(res.status_code, 200)
        text = res.data.decode('utf-8-sig')
        self.assertIn(today.isoformat(), text)
        self.assertNotIn(yesterday.isoformat(), text)
        self.assertNotIn('20.0', text)

    def test_export_month_filter_remains_compatible(self):
        month = date.today().strftime('%Y-%m')
        self.add_expense(None, 10, date.today().isoformat())
        res = self.client.get(f'/api/export?month={month}')
        self.assertEqual(res.status_code, 200)
        self.assertIn(month, res.data.decode('utf-8-sig'))

    def test_export_includes_mood_and_impulse(self):
        self.add_expense(None, 10, mood='tired', impulse=1)
        text = self.client.get('/api/export').data.decode('utf-8-sig')
        self.assertIn('心情', text)
        self.assertIn('冲动消费', text)
        self.assertIn('疲惫', text)
        self.assertIn('是', text)

    # ---------- 访问密码 / 锁定 ----------
    def test_anonymous_visitor_is_redirected_to_login(self):
        anon = self.m.app.test_client()
        res = anon.get('/')
        self.assertEqual(res.status_code, 302)
        self.assertIn('/login', res.headers['Location'])
        self.assertIn('/login', anon.get('/lab').headers['Location'])
        res = anon.get('/api/stats')
        self.assertEqual(res.status_code, 401)
        self.assertTrue(res.get_json()['auth_required'])
        static_res = anon.get('/static/css/common.css')
        self.assertEqual(static_res.status_code, 200)
        static_res.close()

    def test_login_with_correct_password_keeps_long_session(self):
        anon = self.m.app.test_client()
        res = anon.post('/login', data={'password': '123456', 'next': '/transactions'})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.headers['Location'].endswith('/transactions'))
        cookie = res.headers.get('Set-Cookie', '')
        self.assertIn('Expires=', cookie)
        self.assertIn('HttpOnly', cookie)
        self.assertEqual(anon.get('/api/stats').status_code, 200)

    def test_login_with_wrong_password_is_rejected(self):
        anon = self.m.app.test_client()
        res = anon.post('/login', data={'password': 'wrong'})
        self.assertEqual(res.status_code, 401)
        self.assertIn('密码不正确', res.get_data(as_text=True))
        self.assertEqual(anon.get('/api/stats').status_code, 401)

    def test_login_next_cannot_redirect_offsite(self):
        anon = self.m.app.test_client()
        res = anon.post('/login', data={'password': '123456', 'next': 'https://example.com/steal'})
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.headers['Location'].endswith('/'))

    def test_api_login_and_lock(self):
        anon = self.m.app.test_client()
        self.assertEqual(anon.post('/api/login', json={'password': 'bad'}).status_code, 401)
        self.assertEqual(anon.post('/api/login', json={'password': '123456'}).status_code, 200)
        self.assertEqual(anon.get('/api/stats').status_code, 200)
        self.assertEqual(anon.post('/api/lock').status_code, 200)
        self.assertEqual(anon.get('/api/stats').status_code, 401)

    def test_locked_session_requires_password_again(self):
        self.assertEqual(self.client.get('/api/stats').status_code, 200)
        self.assertEqual(self.client.post('/api/lock').status_code, 200)
        self.assertEqual(self.client.get('/api/stats').status_code, 401)
        self.assertEqual(self.client.get('/').status_code, 302)

    def test_lock_rotates_token_and_invalidates_old_cookie(self):
        old_token = self.m.AUTH_TOKEN
        self.assertEqual(self.client.get('/api/stats').status_code, 200)
        self.assertEqual(self.client.post('/api/lock').status_code, 200)
        self.assertNotEqual(self.m.AUTH_TOKEN, old_token)
        # 模拟有人保存了旧会话 Cookie 再回放
        with self.client.session_transaction() as sess:
            sess['auth_token'] = old_token
        self.assertEqual(self.client.get('/api/stats').status_code, 401)

    # ---------- 金钱实验室：情绪账本 ----------
    def test_meta_exposes_moods(self):
        data = self.client.get('/api/meta').get_json()
        self.assertEqual(len(data['moods']), 7)
        self.assertEqual(data['moods'][0]['key'], 'happy')

    def test_transaction_mood_and_impulse_roundtrip(self):
        aid = self.create_account()
        tid = self.add_expense(aid, 42, mood='tired', impulse=1)
        row = next(t for t in self.client.get('/api/transactions').get_json()['items'] if t['id'] == tid)
        self.assertEqual(row['mood'], 'tired')
        self.assertEqual(row['impulse'], 1)

        res = self.client.put(f'/api/transactions/{tid}', json={
            'kind': 'expense', 'amount': 42, 'category': '餐饮', 'account_id': aid,
            'tx_date': date.today().isoformat(), 'note': '', 'mood': 'calm', 'impulse': 0,
        })
        self.assertEqual(res.status_code, 200, res.get_json())
        row = next(t for t in self.client.get('/api/transactions').get_json()['items'] if t['id'] == tid)
        self.assertEqual(row['mood'], 'calm')
        self.assertEqual(row['impulse'], 0)

    def test_transaction_exposes_created_at_to_the_second(self):
        """账单要能看到创建时间：精确到秒，且按 APP_TZ 换算过（不是原样 UTC）。"""
        tid = self.add_expense(None, 12.5)
        row = next(t for t in self.client.get('/api/transactions').get_json()['items']
                   if t['id'] == tid)
        local = row['created_at_local']
        self.assertRegex(local, r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$')

        # 用「偏移量」断言，不依赖跑测试那台机器的时区
        raw = datetime.strptime(row['created_at'], '%Y-%m-%d %H:%M:%S')
        shown = datetime.strptime(local, '%Y-%m-%d %H:%M:%S')
        self.assertEqual((shown - raw).total_seconds(), 8 * 3600,
                         f'created_at_local 应为 UTC+8，实际 {local}')

    def test_created_at_conversion_is_deterministic(self):
        """换算结果不能取决于进程时区：容器是 UTC、开发机是 +8，都应该给同一答案。"""
        self.assertEqual(self.m.created_at_local('2026-12-09 07:15:21'),
                         '2026-12-09 15:15:21')

    def test_created_at_parser_never_drops_data(self):
        m = self.m
        self.assertEqual(m.created_at_local(''), '')
        self.assertEqual(m.created_at_local('not-a-time'), 'not-a-time')

    def test_invalid_mood_is_rejected(self):
        res = self.client.post('/api/transactions', json={
            'kind': 'expense', 'amount': 10, 'category': '餐饮',
            'tx_date': date.today().isoformat(), 'mood': 'chaotic',
        })
        self.assertEqual(res.status_code, 400)
        self.assertIn('心情', res.get_json()['error'])

    def test_mood_stats_aggregate(self):
        self.add_expense(None, 10, mood='happy')
        self.add_expense(None, 5, mood='happy')
        self.add_expense(None, 20, mood='tired')
        self.add_expense(None, 30, mood='tired', impulse=1)
        data = self.client.get('/api/lab/mood?month=' + date.today().strftime('%Y-%m')).get_json()
        self.assertEqual(data['mood_count'], 4)
        self.assertEqual(data['expense_count'], 4)
        self.assertAlmostEqual(data['mood_ratio'], 100.0)
        self.assertEqual(data['top_mood']['key'], 'tired')
        self.assertAlmostEqual(data['top_mood']['amount'], 50)
        self.assertEqual(data['impulse']['count'], 1)
        self.assertAlmostEqual(data['impulse']['amount'], 30)
        self.assertAlmostEqual(data['impulse']['percent'], 46.2)
        self.assertEqual(data['impulse']['top_category'], '餐饮')
        self.assertEqual(len(data['calendar']), 1)
        self.assertIn('疲惫', data['insight']['text'])

    # ---------- 金钱实验室：冷静室 ----------
    def test_cooling_create_early_buy_rejected_then_skip(self):
        aid = self.create_account()
        res = self.client.post('/api/lab/cooling', json={
            'name': '机械键盘', 'amount': 699, 'category': '购物',
            'account_id': aid, 'cooling_days': 3, 'note': '先冷静一下',
        })
        self.assertEqual(res.status_code, 200, res.get_json())
        item_id = res.get_json()['id']

        data = self.client.get('/api/lab/cooling').get_json()
        self.assertEqual(data['summary']['cooling_count'], 1)
        self.assertAlmostEqual(data['summary']['locked_amount'], 699)
        self.assertFalse(data['items'][0]['ready'])

        res = self.client.post(f'/api/lab/cooling/{item_id}/decide', json={'decision': 'bought'})
        self.assertEqual(res.status_code, 400)
        self.assertIn('冷静期', res.get_json()['error'])

        res = self.client.post(f'/api/lab/cooling/{item_id}/decide', json={'decision': 'skipped'})
        self.assertEqual(res.status_code, 200, res.get_json())
        summary = res.get_json()['summary']
        self.assertEqual(summary['cooling_count'], 0)
        self.assertAlmostEqual(summary['saved_total'], 699)
        self.assertEqual(summary['streak'], 1)

        res = self.client.delete(f'/api/lab/cooling/{item_id}')
        self.assertEqual(res.status_code, 400)

    def test_cooling_invalid_payload(self):
        aid = self.create_account()
        res = self.client.post('/api/lab/cooling', json={
            'name': '', 'amount': 1, 'category': '购物', 'account_id': aid})
        self.assertEqual(res.status_code, 400)
        res = self.client.post('/api/lab/cooling', json={
            'name': 'x', 'amount': 1, 'category': '购物', 'account_id': aid, 'cooling_days': 0})
        self.assertEqual(res.status_code, 400)

    def test_cooling_ready_buy_creates_transaction(self):
        aid = self.create_account(balance=1000)
        res = self.client.post('/api/lab/cooling', json={
            'name': '耳机', 'amount': 300, 'category': '购物',
            'account_id': aid, 'cooling_days': 1})
        item_id = res.get_json()['id']
        conn = self.m.connect()
        try:
            conn.execute('UPDATE cooling_items SET unlock_date=? WHERE id=?',
                         ((date.today() - timedelta(days=1)).isoformat(), item_id))
            conn.commit()
        finally:
            conn.close()

        res = self.client.post(f'/api/lab/cooling/{item_id}/decide', json={'decision': 'bought'})
        self.assertEqual(res.status_code, 200, res.get_json())
        item = next(i for i in self.client.get('/api/lab/cooling').get_json()['items'] if i['id'] == item_id)
        self.assertEqual(item['status'], 'bought')
        self.assertIsNotNone(item['transaction_id'])
        self.assertAlmostEqual(self.get_account(aid)['balance'], 700)
        self.assertEqual(self.client.get('/api/transactions').get_json()['items'][0]['note'], '耳机')

        res = self.client.post(f'/api/lab/cooling/{item_id}/decide', json={'decision': 'skipped'})
        self.assertEqual(res.status_code, 400)

    def test_cooling_account_delete_is_blocked(self):
        aid = self.create_account()
        self.client.post('/api/lab/cooling', json={
            'name': '相机', 'amount': 3000, 'category': '购物', 'account_id': aid, 'cooling_days': 7})
        res = self.client.delete(f'/api/accounts/{aid}')
        self.assertEqual(res.status_code, 400)
        self.assertIn('冷静室', res.get_json()['error'])

    # ---------- 金钱实验室：平行人生 ----------
    def test_parallel_payload_averages_recent_months(self):
        first = date.today().replace(day=1)
        prev = (first - timedelta(days=1)).isoformat()
        self.add_expense(None, 100, date.today().isoformat())
        self.add_expense(None, 300, prev)
        data = self.client.get('/api/lab/parallel').get_json()
        self.assertEqual(data['months_used'], 2)
        self.assertAlmostEqual(data['total_avg'], 200)
        self.assertAlmostEqual(sum(c['avg'] for c in data['categories']), 200)
        self.assertIn('~', data['range_label'])

    def test_parallel_empty_is_safe(self):
        data = self.client.get('/api/lab/parallel').get_json()
        self.assertEqual(data['months_used'], 0)
        self.assertEqual(data['categories'], [])
        self.assertAlmostEqual(data['total_avg'], 0)

    # ---------- 时间胶囊 ----------
    def test_capsule_early_open_rejected_then_opens(self):
        self.create_account(balance=1000)
        res = self.client.post('/api/lab/capsules', json={
            'title': '给一年后的自己', 'message': '希望你还在坚持记录。',
            'target_date': (date.today() + timedelta(days=10)).isoformat(), 'target_amount': 5000,
        })
        self.assertEqual(res.status_code, 200, res.get_json())
        cid = res.get_json()['id']
        self.assertEqual(self.client.post(f'/api/lab/capsules/{cid}/open').status_code, 400)

        conn = self.m.connect()
        try:
            conn.execute('UPDATE time_capsules SET target_date=? WHERE id=?',
                         ((date.today() - timedelta(days=1)).isoformat(), cid))
            conn.commit()
        finally:
            conn.close()
        res = self.client.post(f'/api/lab/capsules/{cid}/open')
        self.assertEqual(res.status_code, 200, res.get_json())
        data = res.get_json()
        self.assertEqual(data['item']['opened_at'], date.today().isoformat())
        self.assertAlmostEqual(data['comparison']['net_assets'], 1000)
        self.assertAlmostEqual(data['comparison']['target_amount'], 5000)
        self.assertFalse(data['comparison']['target_reached'])
        self.assertEqual(self.client.delete(f'/api/lab/capsules/{cid}').status_code, 200)

    def test_capsule_rejects_past_target(self):
        res = self.client.post('/api/lab/capsules', json={
            'title': 'x', 'message': 'y', 'target_date': date.today().isoformat()})
        self.assertEqual(res.status_code, 400)
        self.assertIn('目标日期', res.get_json()['error'])

    # ---------- 无支出挑战 ----------
    def test_challenge_tracks_category_spending(self):
        start = (date.today() - timedelta(days=2)).isoformat()
        end = (date.today() + timedelta(days=4)).isoformat()
        self.add_expense(None, 50, (date.today() - timedelta(days=1)).isoformat(), category='购物')
        res = self.client.post('/api/lab/challenges', json={
            'title': '不买购物', 'category': '购物', 'start_date': start, 'end_date': end})
        self.assertEqual(res.status_code, 200, res.get_json())
        data = self.client.get('/api/lab/challenges').get_json()
        item = data['items'][0]
        self.assertEqual(item['failed_days'], 1)
        self.assertEqual(item['success_days'], 2)
        self.assertEqual(item['current_streak'], 1)

        res = self.client.post('/api/lab/challenges', json={
            'title': '不吃外卖', 'category': '餐饮', 'start_date': start, 'end_date': end})
        self.assertEqual(res.status_code, 200, res.get_json())
        items = self.client.get('/api/lab/challenges').get_json()['items']
        food = next(i for i in items if i['category'] == '餐饮')
        self.assertEqual(food['current_streak'], 3)
        self.assertEqual(food['failed_days'], 0)

    def test_challenge_rejects_bad_dates(self):
        res = self.client.post('/api/lab/challenges', json={
            'title': 'x', 'start_date': date.today().isoformat(),
            'end_date': (date.today() - timedelta(days=1)).isoformat()})
        self.assertEqual(res.status_code, 400)

    # ---------- SBTI 人格 / 盲盒 ----------
    def test_sbti_match_is_exact_for_its_own_pattern(self):
        """模式串与某个标准型完全一致时，距离 0、相似度 100%。"""
        dims = [{'value': v} for v in self.m.sbti_pattern_vector('HHH-HMH-MHH-HHH-MHM')]
        ranked = self.m.sbti_match(dims)
        self.assertEqual(ranked[0]['code'], 'CTRL')
        self.assertEqual(ranked[0]['distance'], 0)
        self.assertEqual(ranked[0]['exact'], 15)
        self.assertEqual(ranked[0]['similarity'], 100)

    def test_sbti_similarity_uses_original_manhattan_rule(self):
        """相似度 = (1 - 距离 / 30) × 100，且距离 > 12 时低于 60% 兜底线。"""
        self.assertEqual(self.m.SBTI_MAX_DISTANCE, 30)
        self.assertEqual(self.m.SBTI_FALLBACK_SIMILARITY, 60)
        dims = [{'value': v} for v in self.m.sbti_pattern_vector('HHH-HMH-MHH-HHH-MHM')]
        dims[0]['value'] = 1                      # 一维从 H 拉到 L，距离 +2
        best = self.m.sbti_match(dims)[0]
        self.assertEqual(best['distance'], 2)
        self.assertEqual(best['similarity'], round((1 - 2 / 30) * 100))

    def test_sbti_impulse_rate_drives_decision_style(self):
        """冲动消费占支出 75% → Ac2（决策风格）必须落到 L。"""
        self.add_expense(None, 300, category='购物', impulse=1)
        self.add_expense(None, 100, category='餐饮')
        data = self.client.get('/api/lab/sbti').get_json()
        ac2 = next(d for d in data['dimensions'] if d['key'] == 'Ac2')
        self.assertEqual(ac2['level'], 'L')
        self.assertIn('冲动消费', ac2['evidence'])

    def test_sbti_empty_ledger_refuses_to_judge(self):
        """空账本不能凭空判定人格，但要如实给出「证据不足」的维度。"""
        data = self.client.get('/api/lab/sbti').get_json()
        self.assertFalse(data['ready'])
        self.assertIsNone(data['type'])
        self.assertEqual(len(data['dimensions']), 15)
        self.assertEqual(len(data['types']), 27)
        weak = [d for d in data['dimensions'] if not d['enough']]
        self.assertTrue(weak, '空账本应当有证据不足的维度')

    def test_sbti_old_animal_endpoint_is_gone(self):
        self.assertEqual(self.client.get('/api/lab/animal').status_code, 404)

    def test_blindbox_never_fakes_history_with_recent_record(self):
        """没有往年同月同日记录时必须是空状态，不能拿最近一笔冒充历史。"""
        self.assertFalse(self.client.get('/api/lab/blindbox').get_json()['found'])
        self.add_expense(None, 12, (date.today() - timedelta(days=8)).isoformat())
        data = self.client.get('/api/lab/blindbox').get_json()
        self.assertFalse(data['found'])
        self.assertEqual(data['mode'], 'empty')
        self.assertNotIn('transaction', data)

    def test_blindbox_matches_same_month_day_in_past_year(self):
        today = date.today()
        past = today.replace(year=today.year - 1).isoformat()
        self.add_expense(None, 88, past)
        # 另一天的记录不应被选中
        self.add_expense(None, 9, (today - timedelta(days=1)).isoformat())
        data = self.client.get('/api/lab/blindbox').get_json()
        self.assertTrue(data['found'], data)
        self.assertEqual(data['mode'], 'history')
        self.assertEqual(data['transaction']['amount'], 88)
        self.assertEqual(data['year'], today.year - 1)
        self.assertEqual(data['years_ago'], 1)
        self.assertEqual(data['source_date'][5:], today.strftime('%m-%d'))

    def test_blindbox_has_no_recent_fallback(self):
        """「看看最近一笔」已移除：带 mode 参数也不会拿最近一笔冒充当天的历史。"""
        today = date.today()
        self.add_expense(None, 33, (today - timedelta(days=3)).isoformat())
        self.assertEqual(self.client.get('/api/lab/blindbox').get_json()['mode'], 'empty')
        data = self.client.get('/api/lab/blindbox?mode=recent').get_json()
        self.assertFalse(data['found'])
        self.assertNotIn('transaction', data)

    # ---------- AI 管家 Prompt ----------
    def test_roast_prompt_contains_data(self):
        self.add_expense(None, 66, mood='tired', impulse=1)
        conn = self.m.connect()
        try:
            prompt = self.m.build_roast_prompt(conn, date.today().strftime('%Y-%m'))
        finally:
            conn.close()
        self.assertIn('管家开场', prompt)
        self.assertIn('本月审判', prompt)
        self.assertIn('餐饮', prompt)
        self.assertIn('66.00', prompt)
        self.assertNotIn('本地模型', prompt)

    def test_roast_invalid_month_rejected(self):
        res = self.client.post('/api/roast', json={'month': 'bad'})
        self.assertEqual(res.status_code, 400)

    # ---------- 备份 / 恢复 / PWA / 设置 ----------
    def test_backup_and_restore(self):
        self.create_account(card_name='备份卡')
        res = self.client.get('/api/backup')
        self.assertEqual(res.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(res.data)) as zf:
            self.assertIn('ledger.db', zf.namelist())

        self.assertEqual(self.client.post('/api/restore', data={
            'file': (io.BytesIO(res.data), 'backup.zip'), 'password': 'wrong'},
            content_type='multipart/form-data').status_code, 401)
        bad = io.BytesIO(b'not a zip')
        self.assertEqual(self.client.post('/api/restore', data={
            'file': (bad, 'bad.zip'), 'password': '123456'},
            content_type='multipart/form-data').status_code, 400)
        ok = io.BytesIO(res.data)
        res = self.client.post('/api/restore', data={
            'file': (ok, 'backup.zip'), 'password': '123456'},
            content_type='multipart/form-data')
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertTrue(res.get_json()['ok'])

    def test_pwa_routes(self):
        self.assertEqual(self.client.get('/manifest.webmanifest').status_code, 200)
        self.assertEqual(self.client.get('/sw.js').status_code, 200)
        self.assertIn('/static/css/common.css', self.client.get('/sw.js').get_data(as_text=True))

    def test_favicon_files_and_login_link(self):
        for path in ('/static/favicon.ico', '/static/icons/favicon-32.png'):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, path)
            res.close()
        anon = self.m.app.test_client()
        html = anon.get('/login').get_data(as_text=True)
        self.assertIn('/static/favicon.ico', html)
        self.assertIn('/static/icons/favicon-32.png', html)

    def test_settings_page_requires_login(self):
        anon = self.m.app.test_client()
        self.assertEqual(anon.get('/settings').status_code, 302)
        res = self.client.get('/settings')
        self.assertEqual(res.status_code, 200)
        self.assertIn('数据备份', res.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
