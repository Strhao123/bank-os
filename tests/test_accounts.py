import base64
import io
import os
import sys
import tempfile
import unittest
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
        conn.commit()
        conn.close()

    def create_account(self, **overrides):
        payload = {'bank': '招商银行', 'card_name': '日常卡', 'card_type': 'debit',
                   'channel': 'bank', 'active': 1}
        payload.update(overrides)
        res = self.client.post('/api/accounts', json=payload)
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()['id']

    def get_account(self, aid):
        rows = self.client.get('/api/accounts').get_json()
        return next(a for a in rows if a['id'] == aid)

    def add_expense(self, account_id, amount, tx_date=None):
        res = self.client.post('/api/transactions', json={
            'kind': 'expense', 'amount': amount, 'category': '餐饮',
            'account_id': account_id, 'tx_date': tx_date or date.today().isoformat(),
        })
        self.assertEqual(res.status_code, 200, res.get_json())

    # ---------- 第 5 题：启用/禁用状态 ----------
    def test_create_disabled_account_stays_disabled(self):
        aid = self.create_account(active=0)
        self.assertEqual(self.get_account(aid)['active'], 0)

    def test_create_defaults_to_enabled(self):
        res = self.client.post('/api/accounts', json={'bank': '工商银行', 'card_name': '工资卡'})
        self.assertEqual(res.status_code, 200, res.get_json())
        aid = res.get_json()['id']
        self.assertEqual(self.get_account(aid)['active'], 1)

    def test_create_returns_requested_active_state(self):
        res = self.client.post('/api/accounts', json={
            'bank': '建设银行', 'card_name': '储蓄卡', 'active': 0})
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
            'bank': '中国银行', 'card_name': '测试', 'active': 'maybe'})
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
            'bank': '农业银行', 'card_name': '测试', 'monthly_limit': -1})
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
            'bank': '某银行', 'card_name': '测试', 'channel': 'paypal'})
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
        rows = self.client.get(f'/api/transactions?day={today.isoformat()}').get_json()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['tx_date'], today.isoformat())
        self.assertAlmostEqual(rows[0]['amount'], 10)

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

    # ---------- 访问密码 / 锁定 ----------
    def test_anonymous_visitor_is_redirected_to_login(self):
        anon = self.m.app.test_client()
        res = anon.get('/')
        self.assertEqual(res.status_code, 302)
        self.assertIn('/login', res.headers['Location'])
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


if __name__ == '__main__':
    unittest.main()
