"""账单批量删除：撤销余额/信用卡联动、整批原子回滚与参数校验。"""
import os
import sys
import tempfile
import unittest
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class BatchDeleteTest(unittest.TestCase):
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
        with self.client.session_transaction() as sess:
            sess['auth_token'] = self.m.AUTH_TOKEN
        conn = self.m.connect()
        for table in ('transactions', 'accounts', 'transfers', 'cooling_items',
                      'time_capsules', 'spending_challenges'):
            conn.execute(f'DELETE FROM {table}')
        conn.commit()
        conn.close()

    def category_id(self):
        items = self.client.get('/api/categories').get_json()['items']
        return next(c['id'] for c in items if c['name'] == '餐饮')

    def create_account(self, balance=1000, card_type='debit'):
        res = self.client.post('/api/accounts', json={
            'bank': '招商银行', 'card_name': '日常卡', 'card_type': card_type,
            'channel': 'bank', 'active': 1, 'category_id': self.category_id(),
            'balance_mode': 'auto', 'balance': balance,
            'credit_limit': 5000 if card_type == 'credit' else 0, 'credit_used': 0})
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()['id']

    def add_tx(self, account_id, amount, kind='expense', category='餐饮'):
        res = self.client.post('/api/transactions', json={
            'kind': kind, 'amount': amount, 'category': category,
            'account_id': account_id, 'tx_date': date.today().isoformat()})
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()['id']

    def account(self, aid):
        return next(a for a in self.client.get('/api/accounts').get_json() if a['id'] == aid)

    def batch(self, payload):
        return self.client.post('/api/transactions/batch-delete', json=payload)

    def test_batch_delete_reverses_balance_effects(self):
        aid = self.create_account(1000)
        income_id = self.create_account(50)
        t1 = self.add_tx(aid, 100)
        t2 = self.add_tx(aid, 50)
        t3 = self.add_tx(aid, 30)
        t4 = self.add_tx(income_id, 20, kind='income')
        self.assertAlmostEqual(self.account(aid)['balance'], 820)
        self.assertAlmostEqual(self.account(income_id)['balance'], 70)

        res = self.batch({'ids': [t1, t2, t4]})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(res.get_json(), {'ok': True, 'deleted': 3})
        # 支出撤销回到账户，收入撤销从账户扣回
        self.assertAlmostEqual(self.account(aid)['balance'], 970)
        self.assertAlmostEqual(self.account(income_id)['balance'], 50)
        remaining = self.client.get('/api/transactions').get_json()
        self.assertEqual(remaining['total'], 1)
        self.assertEqual(remaining['items'][0]['id'], t3)

    def test_batch_delete_reverses_credit_used(self):
        aid = self.create_account(card_type='credit')
        t1 = self.add_tx(aid, 100)
        t2 = self.add_tx(aid, 50)
        self.assertAlmostEqual(self.account(aid)['credit_used'], 150)
        res = self.batch({'ids': [t1, t2]})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertAlmostEqual(self.account(aid)['credit_used'], 0)
        self.assertEqual(self.client.get('/api/transactions').get_json()['total'], 0)

    def test_duplicate_ids_are_deduplicated(self):
        aid = self.create_account()
        tid = self.add_tx(aid, 100)
        res = self.batch({'ids': [tid, tid, str(tid)]})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(res.get_json()['deleted'], 1)
        self.assertAlmostEqual(self.account(aid)['balance'], 1000)

    def test_missing_id_rolls_back_whole_batch(self):
        aid = self.create_account()
        t1 = self.add_tx(aid, 100)
        t2 = self.add_tx(aid, 50)
        res = self.batch({'ids': [t1, 999999]})
        self.assertEqual(res.status_code, 400)
        self.assertIn('不存在', res.get_json()['error'])
        # 不删任何一条，余额保持原样
        self.assertEqual(self.client.get('/api/transactions').get_json()['total'], 2)
        self.assertAlmostEqual(self.account(aid)['balance'], 850)
        ids = {t['id'] for t in self.client.get('/api/transactions').get_json()['items']}
        self.assertEqual(ids, {t1, t2})

    def test_invalid_payloads_rejected(self):
        aid = self.create_account()
        tid = self.add_tx(aid, 100)
        for payload in [
            {},
            {'ids': []},
            {'ids': None},
            {'ids': '1,2'},
            {'ids': ['abc']},
            {'ids': [0]},
            {'ids': [-3]},
            {'ids': list(range(1, 502))},
        ]:
            res = self.batch(payload)
            self.assertEqual(res.status_code, 400, (payload, res.get_json()))
        self.assertEqual(self.client.get('/api/transactions').get_json()['total'], 1)
        self.assertAlmostEqual(self.account(aid)['balance'], 900)
        self.assertEqual(self.client.get('/api/transactions').get_json()['items'][0]['id'], tid)

    def test_only_batch_delete_endpoint_is_exposed(self):
        # 批量改分类 / 账户 / 类型的旧接口已移除
        res = self.client.post('/api/transactions/batch', json={'ids': [1]})
        self.assertEqual(res.status_code, 404)


if __name__ == '__main__':
    unittest.main()
