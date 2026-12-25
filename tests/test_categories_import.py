"""分类管理、账户关联分类、流水明细字段与微信/支付宝导入的回归测试。"""
import io
import os
import sys
import tempfile
import unittest
from datetime import date, datetime

from openpyxl import Workbook

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class CategoryImportTest(unittest.TestCase):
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

    # ---------- 辅助 ----------
    def category_id(self, name='餐饮'):
        items = self.client.get('/api/categories').get_json()['items']
        return next(c['id'] for c in items if c['name'] == name)

    def create_account(self, **overrides):
        payload = {'bank': '招商银行', 'card_name': '饭钱', 'card_type': 'debit',
                   'channel': 'bank', 'active': 1, 'category_id': self.category_id('餐饮'),
                   'balance_mode': 'auto', 'balance': 1000}
        payload.update(overrides)
        res = self.client.post('/api/accounts', json=payload)
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()['id']

    def account(self, aid):
        return next(a for a in self.client.get('/api/accounts').get_json() if a['id'] == aid)

    def upload(self, filename, blob, preview=False):
        data = {'file': (io.BytesIO(blob), filename)}
        if preview:
            data['preview'] = '1'
        return self.client.post('/api/transactions/import', data=data,
                                content_type='multipart/form-data')

    @staticmethod
    def wx_xlsx(rows):
        wb = Workbook()
        ws = wb.active
        ws.append(['微信支付账单明细'])
        ws.append(['微信昵称：[测试]'])
        ws.append([])
        ws.append(['交易时间', '交易类型', '交易对方', '商品', '收/支', '金额(元)',
                   '支付方式', '当前状态', '交易单号', '商户单号', '备注'])
        for row in rows:
            ws.append(row)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    @staticmethod
    def ali_csv(rows):
        header = ('交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,'
                  '交易状态,交易订单号,商家订单号,备注,')
        lines = ['导出信息：', '共4笔记录', '----', header]
        lines.extend(rows)
        return ('\n'.join(lines) + '\n').encode('gbk')

    # ---------- 分类管理 ----------
    def test_default_categories_are_seeded(self):
        names = [c['name'] for c in self.client.get('/api/categories').get_json()['items']]
        for name in ('餐饮', '交通', '购物', '工资', '兼职'):
            self.assertIn(name, names)
        meta = self.client.get('/api/meta').get_json()
        self.assertIn('categories', meta)
        self.assertEqual([c['name'] for c in meta['categories']], names)

    def test_category_crud_and_rename_cascades_transactions(self):
        aid = self.create_account()
        tid = self.client.post('/api/transactions', json={
            'kind': 'expense', 'amount': 12, 'category': '餐饮', 'account_id': aid,
            'tx_date': date.today().isoformat()}).get_json()['id']

        res = self.client.post('/api/categories', json={'name': '宠物'})
        self.assertEqual(res.status_code, 200, res.get_json())
        pet_id = res.get_json()['id']
        self.assertEqual(self.client.post('/api/categories', json={'name': '宠物'}).status_code, 400)
        self.assertEqual(self.client.post('/api/categories', json={'name': '  '}).status_code, 400)

        food_id = self.category_id('餐饮')
        # 被账单和账户使用中：不允许删除
        res = self.client.delete(f'/api/categories/{food_id}')
        self.assertEqual(res.status_code, 400)
        self.assertIn('不能删除', res.get_json()['error'])

        # 重命名会同步账单里的分类文本
        res = self.client.put(f'/api/categories/{food_id}', json={'name': '吃饭'})
        self.assertEqual(res.status_code, 200, res.get_json())
        tx = next(t for t in self.client.get('/api/transactions').get_json()['items'] if t['id'] == tid)
        self.assertEqual(tx['category'], '吃饭')
        self.assertEqual(self.account(aid)['category_name'], '吃饭')
        # 改回原名，避免影响同类中其他用例
        self.assertEqual(self.client.put(f'/api/categories/{food_id}', json={'name': '餐饮'}).status_code, 200)

        # 未使用的分类可直接删除
        self.assertEqual(self.client.delete(f'/api/categories/{pet_id}').status_code, 200)
        names = [c['name'] for c in self.client.get('/api/categories').get_json()['items']]
        self.assertNotIn('宠物', names)

    def test_account_requires_valid_category(self):
        res = self.client.post('/api/accounts', json={'bank': '招商银行', 'card_name': '无分类'})
        self.assertEqual(res.status_code, 400)
        self.assertIn('分类', res.get_json()['error'])
        res = self.client.post('/api/accounts', json={
            'bank': '招商银行', 'card_name': '坏分类', 'category_id': 999999})
        self.assertEqual(res.status_code, 400)
        res = self.client.post('/api/accounts', json={
            'bank': '招商银行', 'card_name': '好分类', 'category_id': self.category_id('餐饮')})
        self.assertEqual(res.status_code, 200, res.get_json())
        row = self.account(res.get_json()['id'])
        self.assertEqual(row['category_name'], '餐饮')

    # ---------- 账单扩展字段 ----------
    def test_transaction_details_roundtrip_and_search(self):
        aid = self.create_account()
        payload = {
            'kind': 'expense', 'amount': 23.5, 'category': '餐饮', 'account_id': aid,
            'tx_date': '2026-12-24', 'tx_time': '2026-12-24 12:30:45',
            'counterparty': '瑞幸咖啡', 'goods': '生椰拿铁', 'payment_method': '招商银行储蓄卡(3908)',
            'status': '支付成功', 'trade_no': 'TX-001', 'merchant_no': 'M-001',
            'note': '下午茶', 'mood': 'happy', 'impulse': 1,
        }
        res = self.client.post('/api/transactions', json=payload)
        self.assertEqual(res.status_code, 200, res.get_json())
        tid = res.get_json()['id']
        tx = next(t for t in self.client.get('/api/transactions').get_json()['items'] if t['id'] == tid)
        for key, value in payload.items():
            if key == 'tx_time':
                self.assertEqual(tx[key], value)
            else:
                self.assertEqual(tx[key], value)
        # 搜索交易对方也能命中
        data = self.client.get('/api/transactions?search=瑞幸').get_json()
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['items'][0]['id'], tid)

        # 编辑时未提交的明细字段保留原值
        res = self.client.put(f'/api/transactions/{tid}', json={
            'kind': 'expense', 'amount': 25, 'category': '餐饮', 'account_id': aid,
            'tx_date': '2026-12-24'})
        self.assertEqual(res.status_code, 200, res.get_json())
        tx = next(t for t in self.client.get('/api/transactions').get_json()['items'] if t['id'] == tid)
        self.assertEqual(tx['amount'], 25)
        self.assertEqual(tx['counterparty'], '瑞幸咖啡')
        self.assertEqual(tx['trade_no'], 'TX-001')
        # 导出包含规范化后的明细列
        csv_text = self.client.get('/api/export?month=2026-12').data.decode('utf-8-sig')
        self.assertIn('交易对方', csv_text)
        self.assertIn('瑞幸咖啡', csv_text)
        self.assertIn('TX-001', csv_text)

    def test_missing_or_unknown_category_rejected(self):
        aid = self.create_account()
        res = self.client.post('/api/transactions', json={
            'kind': 'expense', 'amount': 10, 'account_id': aid,
            'tx_date': date.today().isoformat()})
        self.assertEqual(res.status_code, 400)
        res = self.client.post('/api/transactions', json={
            'kind': 'expense', 'amount': 10, 'category': '不存在的分类',
            'account_id': aid, 'tx_date': date.today().isoformat()})
        self.assertEqual(res.status_code, 400)

    # ---------- 微信导入 ----------
    def test_wechat_import_preview_blocks_until_payment_method_matched(self):
        bank_aid = self.create_account(bank='招商银行', card_name='本人饭钱',
                                       card_number='6214837506183908', balance=1000)
        wx_aid = self.create_account(channel='wechat', bank='微信', card_name='零钱',
                                     channel_account='wx-test', balance=100)
        rows = [
            [datetime(2026, 12, 24, 12, 0, 0), '商户消费', '瑞幸咖啡', '生椰拿铁', '支出', 12.9,
             '招商银行储蓄卡(3908)', '支付成功', 'WXTX001', 'WXM001', '/'],
            [datetime(2026, 12, 24, 13, 0, 0), '微信红包', '妈', '/', '收入', 9.9,
             '/', '已存入零钱', 'WXTX002', 'WXM002', '/'],
            [datetime(2026, 12, 24, 14, 0, 0), '零钱提现', '建设银行(1739)', '/', '/', 120,
             '建设银行储蓄卡(1739)', '提现已到账', 'WXTX003', '/', '服务费¥0.12'],
            [datetime(2026, 12, 24, 15, 0, 0), '商户消费', '某早餐店', '肠粉', '支出', 5,
             '农业银行储蓄卡(0577)', '支付成功', 'WXTX004', '/', '/'],
        ]
        blob = self.wx_xlsx(rows)
        res = self.upload('微信支付账单流水文件.xlsx', blob, preview=True)
        self.assertEqual(res.status_code, 200, res.get_json())
        preview = res.get_json()
        self.assertEqual(preview['source'], 'wechat')
        self.assertEqual(preview['total'], 4)
        self.assertEqual(preview['skipped_neutral'], 1)
        self.assertEqual(preview['importable'], 2)
        self.assertEqual(preview['unmatched'], [{'payment_method': '农业银行储蓄卡(0577)', 'count': 1}])
        self.assertFalse(preview['can_import'])

        # 有未匹配支付方式时提交被拒，且一条都不写入
        res = self.upload('微信支付账单流水文件.xlsx', blob)
        self.assertEqual(res.status_code, 400)
        self.assertIn('农业银行储蓄卡(0577)', res.get_json()['error'])
        self.assertEqual(self.client.get('/api/transactions').get_json()['total'], 0)

        # 新建对应账户后可以导入
        self.create_account(bank='农业银行', card_name='旅游消费', card_number='6228480617124210577',
                            category_id=self.category_id('娱乐'))
        res = self.upload('微信支付账单流水文件.xlsx', blob)
        self.assertEqual(res.status_code, 200, res.get_json())
        result = res.get_json()
        self.assertEqual(result['imported'], 3)
        self.assertEqual(result['skipped_neutral'], 1)
        data = self.client.get('/api/transactions?search=瑞幸').get_json()
        self.assertEqual(data['total'], 1)
        tx = data['items'][0]
        self.assertEqual(tx['tx_time'], '2026-12-24 12:00:00')
        self.assertEqual(tx['tx_date'], '2026-12-24')
        self.assertEqual(tx['counterparty'], '瑞幸咖啡')
        self.assertEqual(tx['goods'], '生椰拿铁')
        self.assertEqual(tx['payment_method'], '招商银行储蓄卡(3908)')
        self.assertEqual(tx['status'], '支付成功')
        self.assertEqual(tx['trade_no'], 'WXTX001')
        self.assertEqual(tx['merchant_no'], 'WXM001')
        self.assertEqual(tx['source'], 'wechat')
        self.assertEqual(tx['category'], '餐饮')
        self.assertEqual(tx['account_id'], bank_aid)
        self.assertAlmostEqual(self.account(bank_aid)['balance'], 1000 - 12.9)
        agri = next(a for a in self.client.get('/api/accounts').get_json()
                    if a['bank'] == '农业银行' and a['card_name'] == '旅游消费')
        self.assertEqual(agri['category_name'], '娱乐')
        self.assertAlmostEqual(agri['balance'], 1000 - 5)
        # 红包收入入零钱，归到微信账户
        red = self.client.get('/api/transactions?search=WXTX002').get_json()['items'][0]
        self.assertEqual(red['kind'], 'income')
        self.assertEqual(red['account_id'], wx_aid)
        self.assertEqual(red['payment_method'], '零钱')
        self.assertAlmostEqual(self.account(wx_aid)['balance'], 100 + 9.9)

        # 重复导入同一文件会被去重
        res = self.upload('微信支付账单流水文件.xlsx', blob, preview=True)
        again = res.get_json()
        self.assertEqual(again['duplicates'], 3)
        self.assertEqual(again['importable'], 0)
        self.assertFalse(again['can_import'])
        res = self.upload('微信支付账单流水文件.xlsx', blob)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.client.get('/api/transactions').get_json()['total'], 3)

    # ---------- 支付宝导入 ----------
    def test_alipay_csv_import_matches_card_tail_and_huabei(self):
        bank_aid = self.create_account(bank='招商银行', card_name='本人饭钱',
                                       card_number='6214837506183908', balance=1000)
        rows = [
            '2026-12-24 20:23:55,日用百货,大昌超市里村店,/,江门市大昌超市有限公司,支出,10.46,招商银行储蓄卡(3908)&红包,交易成功,ALI001\t,ALM001\t,,',
            '2026-12-20 11:33:45,退款,淘宝闪购,/,退款-外卖订单,不计收支,13.80,招商银行储蓄卡(3908),退款成功,ALI002*ALI003,ALM002,,',
            '2026-12-16 08:06:38,日用百货,广东美宜佳便利店有限公司,/,美宜佳粤38409店,支出,0.00,碰一下立减,交易成功,ALI004\t,ALM004,,',
            '2026-12-16 21:49:48,餐饮美食,赵一鸣,/,蓬江区泽林零食店(个体工商户),支出,4.29,花呗&红包&到店支付立减券,交易成功,ALI005\t,ALM005,,',
        ]
        blob = self.ali_csv(rows)
        # 还没有花呗账户：预览会提示未匹配并阻止导入
        preview = self.upload('支付宝交易明细.csv', blob, preview=True).get_json()
        self.assertEqual(preview['source'], 'alipay')
        self.assertEqual(preview['total'], 4)
        self.assertEqual(preview['skipped_neutral'], 1)
        self.assertEqual(preview['skipped_zero'], 1)
        self.assertEqual(preview['importable'], 1)
        self.assertEqual(preview['unmatched'][0]['payment_method'], '花呗&红包&到店支付立减券')
        self.assertFalse(preview['can_import'])

        huabei_aid = self.create_account(channel='alipay', bank='花呗', card_name='花呗',
                                         category_id=self.category_id('购物'), balance=0)
        res = self.upload('支付宝交易明细.csv', blob)
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(res.get_json()['imported'], 2)
        all_items = self.client.get('/api/transactions').get_json()['items']
        by_no = {t['trade_no']: t for t in all_items}
        self.assertIn('ALI001', by_no)
        tx = by_no['ALI001']
        self.assertEqual(tx['counterparty'], '大昌超市里村店')
        self.assertEqual(tx['goods'], '江门市大昌超市有限公司')
        self.assertEqual(tx['payment_method'], '招商银行储蓄卡(3908)&红包')
        self.assertEqual(tx['status'], '交易成功')
        self.assertEqual(tx['merchant_no'], 'ALM001')
        self.assertEqual(tx['source'], 'alipay')
        self.assertEqual(tx['category'], '餐饮')
        self.assertEqual(tx['account_id'], bank_aid)
        hb = by_no['ALI005']
        self.assertEqual(hb['category'], '购物')
        self.assertEqual(hb['account_id'], huabei_aid)
        self.assertEqual(hb['amount'], 4.29)

    def test_import_matches_by_card_tail_only_ignoring_bank_name(self):
        """支付方式只按括号内 4 位卡号尾号匹配账户，不要求银行名一致。"""
        aid = self.create_account(bank='招商银行', card_name='本人饭钱',
                                  card_number='6214837506183908', balance=1000)
        rows = [
            '2026-12-24 20:23:55,日用百货,大昌超市里村店,/,江门市大昌超市有限公司,支出,10.46,云闪付-中国银行(3908)&红包,交易成功,TAIL001\t,TM001,,',
        ]
        preview = self.upload('支付宝交易明细.csv', self.ali_csv(rows), preview=True).get_json()
        self.assertTrue(preview['can_import'], preview)
        self.assertEqual(preview['unmatched'], [])
        self.assertEqual(preview['importable'], 1)
        res = self.upload('支付宝交易明细.csv', self.ali_csv(rows))
        self.assertEqual(res.status_code, 200, res.get_json())
        tx = self.client.get('/api/transactions?search=TAIL001').get_json()['items'][0]
        self.assertEqual(tx['account_id'], aid)
        self.assertAlmostEqual(self.account(aid)['balance'], 1000 - 10.46)

    def test_non_card_payment_method_falls_back_to_channel_wallet(self):
        """花呗等不带卡号的方式：无同名账户时归到支付宝钱包账户，不阻止导入。"""
        self.create_account(bank='招商银行', card_name='本人饭钱',
                            card_number='6214837506183908', balance=1000)
        alipay_aid = self.create_account(channel='alipay', bank='支付宝', card_name='支付宝',
                                         category_id=self.category_id('其他'), balance=0,
                                         balance_mode='manual')
        rows = [
            '2026-12-16 21:49:48,餐饮美食,赵一鸣,/,蓬江区泽林零食店(个体工商户),支出,4.29,花呗&红包&到店支付立减券,交易成功,FALLBACK001\t,FM001,,',
            '2026-12-05 19:04:58,餐饮美食,库迪管理(苏州)有限公司,/,高山抹茶清爽椰等（共2件）,支出,1.00,花呗,交易成功,FALLBACK002\t,FM002,,',
        ]
        preview = self.upload('支付宝交易明细.csv', self.ali_csv(rows), preview=True).get_json()
        self.assertTrue(preview['can_import'], preview)
        self.assertEqual(preview['unmatched'], [])
        self.assertEqual(preview['importable'], 2)
        res = self.upload('支付宝交易明细.csv', self.ali_csv(rows))
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertEqual(res.get_json()['imported'], 2)
        tx = self.client.get('/api/transactions?search=FALLBACK001').get_json()['items'][0]
        self.assertEqual(tx['account_id'], alipay_aid)
        self.assertEqual(tx['category'], '其他')
        self.assertAlmostEqual(self.account(alipay_aid)['balance'], 0)  # 手动管理余额不变

    def test_card_number_without_matching_account_still_blocks(self):
        """带卡号却找不到尾号对应账户时仍阻止导入，不会误归到钱包账户。"""
        self.create_account(channel='alipay', bank='支付宝', card_name='支付宝',
                            category_id=self.category_id('其他'), balance=0)
        rows = [
            '2026-12-24 20:23:55,日用百货,某超市,/,某超市,支出,10.46,农业银行储蓄卡(0577),交易成功,CARDMISS001\t,CM001,,',
        ]
        preview = self.upload('支付宝交易明细.csv', self.ali_csv(rows), preview=True).get_json()
        self.assertFalse(preview['can_import'])
        self.assertEqual(preview['unmatched'], [{'payment_method': '农业银行储蓄卡(0577)', 'count': 1}])
        res = self.upload('支付宝交易明细.csv', self.ali_csv(rows))
        self.assertEqual(res.status_code, 400)

    def test_duplicate_card_tail_uses_bank_name_to_disambiguate(self):
        """两个账户尾号相同时，用支付方式里的银行名区分，不随便取第一个。"""
        cmb_aid = self.create_account(bank='招商银行', card_name='饭钱',
                                      card_number='6214837506183908', category_id=self.category_id('餐饮'))
        icbc_aid = self.create_account(bank='工商银行', card_name='应酬',
                                       card_number='6222032012001183908', category_id=self.category_id('娱乐'))
        rows = [
            '2026-12-24 20:23:55,日用百货,大昌超市,/,大昌超市,支出,10.46,招商银行储蓄卡(3908)&红包,交易成功,DUP001\t,DM001,,',
            '2026-12-24 21:00:00,餐饮美食,某餐厅,/,某餐厅,支出,20.00,云闪付-工商银行(3908),交易成功,DUP002\t,DM002,,',
        ]
        preview = self.upload('支付宝交易明细.csv', self.ali_csv(rows), preview=True).get_json()
        self.assertTrue(preview['can_import'], preview)
        self.assertEqual(preview['ambiguous'], [])
        self.assertEqual(preview['importable'], 2)
        res = self.upload('支付宝交易明细.csv', self.ali_csv(rows))
        self.assertEqual(res.status_code, 200, res.get_json())
        first = self.client.get('/api/transactions?search=DUP001').get_json()['items'][0]
        second = self.client.get('/api/transactions?search=DUP002').get_json()['items'][0]
        self.assertEqual(first['account_id'], cmb_aid)
        self.assertEqual(first['category'], '餐饮')
        self.assertEqual(second['account_id'], icbc_aid)
        self.assertEqual(second['category'], '娱乐')

    def test_duplicate_card_tail_same_bank_is_ambiguous_until_deactivated(self):
        """同银行同尾号且都启用时无法唯一确定：阻止导入并列出候选；停用其一后按唯一启用账户匹配。"""
        first_aid = self.create_account(bank='招商银行', card_name='饭钱',
                                        card_number='6214837506183908')
        second_aid = self.create_account(bank='招商银行', card_name='早餐',
                                         card_number='6214837506193908')
        rows = [
            '2026-12-24 20:23:55,日用百货,大昌超市,/,大昌超市,支出,10.46,招商银行储蓄卡(3908),交易成功,AMB001\t,AM001,,',
        ]
        preview = self.upload('支付宝交易明细.csv', self.ali_csv(rows), preview=True).get_json()
        self.assertFalse(preview['can_import'])
        self.assertEqual(preview['unmatched'], [])
        self.assertEqual(preview['ambiguous'], [{
            'payment_method': '招商银行储蓄卡(3908)', 'count': 1,
            'candidates': ['招商银行 · 饭钱', '招商银行 · 早餐'],
        }])
        res = self.upload('支付宝交易明细.csv', self.ali_csv(rows))
        self.assertEqual(res.status_code, 400)
        self.assertIn('多个账户', res.get_json()['error'])
        self.assertIn('招商银行 · 饭钱', res.get_json()['error'])
        self.assertEqual(self.client.get('/api/transactions').get_json()['total'], 0)

        # 停用第二个账户后，尾号 3908 只剩一个启用账户，按它匹配
        res = self.client.put(f'/api/accounts/{second_aid}', json={'active': 0})
        self.assertEqual(res.status_code, 200, res.get_json())
        preview = self.upload('支付宝交易明细.csv', self.ali_csv(rows), preview=True).get_json()
        self.assertTrue(preview['can_import'], preview)
        self.assertEqual(preview['ambiguous'], [])
        res = self.upload('支付宝交易明细.csv', self.ali_csv(rows))
        self.assertEqual(res.status_code, 200, res.get_json())
        tx = self.client.get('/api/transactions?search=AMB001').get_json()['items'][0]
        self.assertEqual(tx['account_id'], first_aid)
        self.assertAlmostEqual(self.account(first_aid)['balance'], 1000 - 10.46)

    def test_duplicate_card_tail_with_unmatched_bank_is_ambiguous(self):
        """尾号对应多个账户，但支付方式里的银行名谁也对不上时，同样阻止导入。"""
        self.create_account(bank='招商银行', card_name='饭钱',
                            card_number='6214837506183908')
        self.create_account(bank='工商银行', card_name='应酬',
                            card_number='6222032012001183908')
        rows = [
            '2026-12-24 20:23:55,日用百货,大昌超市,/,大昌超市,支出,10.46,农业银行储蓄卡(3908),交易成功,AMB002\t,AM002,,',
        ]
        preview = self.upload('支付宝交易明细.csv', self.ali_csv(rows), preview=True).get_json()
        self.assertFalse(preview['can_import'])
        self.assertEqual(len(preview['ambiguous']), 1)
        self.assertEqual(len(preview['ambiguous'][0]['candidates']), 2)
        res = self.upload('支付宝交易明细.csv', self.ali_csv(rows))
        self.assertEqual(res.status_code, 400)

    def test_import_rejects_unsupported_or_malformed_file(self):
        res = self.upload('账单.xls', b'not an excel')
        self.assertEqual(res.status_code, 400)
        self.assertIn('.xls', res.get_json()['error'])
        res = self.upload('账单.xlsx', b'not an excel')
        self.assertEqual(res.status_code, 400)
        res = self.upload('随便.csv', 'a,b,c\n1,2,3\n'.encode('utf-8'))
        self.assertEqual(res.status_code, 400)

    def test_import_blocks_account_without_category(self):
        aid = self.create_account(card_number='6214837506183908')
        conn = self.m.connect()
        conn.execute('UPDATE accounts SET category_id=NULL WHERE id=?', (aid,))
        conn.commit()
        conn.close()
        rows = [
            [datetime(2026, 12, 24, 12, 0, 0), '商户消费', '瑞幸咖啡', '咖啡', '支出', 12.9,
             '招商银行储蓄卡(3908)', '支付成功', 'WXTX101', 'WXM101', '/'],
        ]
        preview = self.upload('wx.xlsx', self.wx_xlsx(rows), preview=True).get_json()
        self.assertFalse(preview['can_import'])
        self.assertEqual(preview['unclassified'][0]['account'], '招商银行 · 饭钱')
        res = self.upload('wx.xlsx', self.wx_xlsx(rows))
        self.assertEqual(res.status_code, 400)
        self.assertIn('尚未关联分类', res.get_json()['error'])


class EmptyCategoriesTest(unittest.TestCase):
    """分类删空后不应在下次连接时被自动补回。"""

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
        cls.client = cls.m.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_empty_categories_stay_empty(self):
        with self.client.session_transaction() as sess:
            sess['auth_token'] = self.m.AUTH_TOKEN
        conn = self.m.connect()
        self.assertGreater(conn.execute('SELECT COUNT(*) FROM categories').fetchone()[0], 0)
        conn.execute('DELETE FROM categories')
        conn.commit()
        conn.close()
        # 新连接（模拟下次请求）不会重新灌入默认分类
        data = self.client.get('/api/categories').get_json()
        self.assertEqual(data['items'], [])
        self.assertEqual(self.client.get('/api/meta').get_json()['categories'], [])
        res = self.client.post('/api/accounts', json={
            'bank': '招商银行', 'card_name': '无分类', 'category_id': 1})
        self.assertEqual(res.status_code, 400)


if __name__ == '__main__':
    unittest.main()
