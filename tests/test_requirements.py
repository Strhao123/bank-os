"""九项需求的回归测试：规则正确性、数据完整性、AI 输出可信度与配置能力。"""
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class RequirementTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ['DATA_DIR'] = cls.tmp.name
        os.environ.pop('AI_API_KEY', None)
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
                      'time_capsules', 'spending_challenges', 'app_settings'):
            conn.execute(f'DELETE FROM {table}')
        conn.commit()
        conn.close()

    def add_tx(self, amount, kind='expense', tx_date=None, note='', category='餐饮',
               mood='', impulse=0, account_id=None):
        res = self.client.post('/api/transactions', json={
            'kind': kind, 'amount': amount, 'category': category,
            'tx_date': tx_date or date.today().isoformat(), 'note': note,
            'mood': mood, 'impulse': impulse, 'account_id': account_id,
        })
        self.assertEqual(res.status_code, 200, res.get_json())
        return res.get_json()['id']

    # ---------- 需求 1：历史上的今天 ----------
    def test_blindbox_empty_when_only_current_year_record(self):
        today = date.today()
        self.add_tx(20, tx_date=today.isoformat())
        data = self.client.get('/api/lab/blindbox').get_json()
        self.assertFalse(data['found'])
        self.assertEqual(data['mode'], 'empty')
        self.assertEqual(data['month_day'], today.strftime('%m-%d'))

    def test_blindbox_never_returns_current_year(self):
        today = date.today()
        self.add_tx(20, tx_date=today.isoformat())
        data = self.client.get('/api/lab/blindbox').get_json()
        self.assertNotEqual(data.get('mode'), 'history')

    def test_blindbox_picks_latest_past_year_match(self):
        today = date.today()
        self.add_tx(11, tx_date=today.replace(year=today.year - 3).isoformat())
        self.add_tx(22, tx_date=today.replace(year=today.year - 1).isoformat())
        data = self.client.get('/api/lab/blindbox').get_json()
        self.assertTrue(data['found'])
        self.assertEqual(data['transaction']['amount'], 22)
        self.assertEqual(data['years_ago'], 1)

    # ---------- 需求 3：账单分页 ----------
    def test_pagination_page_counts_for_all_page_sizes(self):
        for i in range(66):
            self.add_tx(1 + i, tx_date=date.today().isoformat())
        expected = {10: 7, 20: 4, 50: 2, 100: 1}
        for size, pages in expected.items():
            data = self.client.get(f'/api/transactions?page=1&page_size={size}').get_json()
            self.assertEqual(data['total'], 66)
            self.assertEqual(data['page_size'], size)
            self.assertEqual(data['pages'], pages, size)
            self.assertEqual(len(data['items']), min(size, 66))

    def test_pagination_second_page_has_no_overlap(self):
        for i in range(25):
            self.add_tx(1, tx_date=date.today().isoformat(), note=f'note-{i}')
        first = self.client.get('/api/transactions?page=1&page_size=10').get_json()['items']
        second = self.client.get('/api/transactions?page=2&page_size=10').get_json()['items']
        self.assertEqual(len(first), 10)
        self.assertEqual(len(second), 10)
        ids = {t['id'] for t in first} & {t['id'] for t in second}
        self.assertEqual(ids, set())

    def test_pagination_falls_back_for_invalid_page_size(self):
        self.add_tx(5)
        data = self.client.get('/api/transactions?page_size=37').get_json()
        self.assertEqual(data['page_size'], 20)
        self.assertEqual(self.client.get('/api/transactions?page=abc').get_json()['page'], 1)

    def test_pagination_respects_filters_and_totals(self):
        today = date.today()
        self.add_tx(10, tx_date=today.isoformat(), category='餐饮')
        self.add_tx(30, tx_date=today.isoformat(), category='交通')
        data = self.client.get(f'/api/transactions?month={today.strftime("%Y-%m")}&category=餐饮&page_size=10').get_json()
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['items'][0]['category'], '餐饮')
        self.assertAlmostEqual(data['expense'], 10.0)
        self.assertAlmostEqual(data['income'], 0.0)

    def test_pagination_clamps_out_of_range_page(self):
        self.add_tx(5)
        data = self.client.get('/api/transactions?page=99&page_size=10').get_json()
        self.assertEqual(data['page'], 1)
        self.assertEqual(len(data['items']), 1)

    # ---------- 需求 4：账户面板没有内部滚动 ----------
    def test_analytics_accounts_panel_has_no_inner_scroll(self):
        html = self.client.get('/analytics').get_data(as_text=True)
        self.assertIn('id="bsList"', html)
        self.assertNotIn('list-scroll', html)
        css = open(os.path.join(ROOT, 'static', 'css', 'modules.css'), encoding='utf-8').read()
        block = css.split('.bs-list{')[1].split('}')[0]
        self.assertNotIn('max-height', block)
        self.assertNotIn('overflow', block)

    # ---------- 需求 5 / 6：fact pack 覆盖全部账单与备注 ----------
    def test_fact_pack_includes_every_transaction_and_note(self):
        today = date.today().isoformat()
        ids = [self.add_tx(12.5, tx_date=today, note='早饭加豆浆'),
               self.add_tx(88, tx_date=today, note='打车去机场'),
               self.add_tx(300, kind='income', category='工资', tx_date=today)]
        conn = self.m.connect()
        try:
            ctx = self.m.build_fact_pack(conn, today[:7])
        finally:
            conn.close()
        self.assertEqual(ctx['coverage']['transactions_total'], 3)
        self.assertEqual(ctx['coverage']['notes_total'], 2)
        self.assertEqual(len(ctx['transactions']), 3)
        prompt = self.m.build_report_prompt(ctx)
        for tid in ids:
            self.assertIn(f'[{tid}]', prompt)
        for note in ('早饭加豆浆', '打车去机场'):
            self.assertIn(note, prompt)
        self.assertIn('数据覆盖', prompt)

    def test_roast_prompt_uses_same_fact_pack(self):
        today = date.today().isoformat()
        self.add_tx(12.5, tx_date=today, note='便利店关东煮')
        conn = self.m.connect()
        try:
            prompt = self.m.build_roast_prompt(conn, today[:7])
        finally:
            conn.close()
        self.assertIn('便利店关东煮', prompt)
        self.assertIn('逐笔明细', prompt)
        self.assertIn('管家开场', prompt)

    # ---------- 需求 8：AI 输出与账本一致 ----------
    def _ctx(self):
        today = date.today()
        self.add_tx(1000, kind='income', category='工资', tx_date=today.isoformat())
        self.add_tx(200, tx_date=today.isoformat(), category='餐饮', note='聚餐')
        conn = self.m.connect()
        try:
            return self.m.build_fact_pack(conn, today.strftime('%Y-%m'))
        finally:
            conn.close()

    def test_audit_accepts_output_built_from_facts(self):
        ctx = self._ctx()
        text = ('## 本期概览\n本月收入 1000.00 元，支出 200.00 元，结余 800.00 元，结余率 80.0%。\n'
                '## 收支结构\n- 餐饮：200.00 元，占支出 100.0%\n'
                '## 账户与额度\n所有账户都没有设置月消费上限。\n'
                '## 下月建议\n餐饮是唯一支出项。')
        audit = self.m.audit_ai_output(text, ctx)
        self.assertTrue(audit['ok'], audit['issues'])

    def test_audit_rejects_wrong_balance_magnitude(self):
        ctx = self._ctx()
        audit = self.m.audit_ai_output('## 本期概览\n结余居然还剩个 7 毛几。', ctx)
        self.assertFalse(audit['ok'])
        self.assertTrue(any('毛' in i or '金额' in i for i in audit['issues']))

    def test_audit_rejects_over_limit_when_nothing_is_over(self):
        ctx = self._ctx()
        audit = self.m.audit_ai_output('## 账户与额度\n建议关注“本人饭钱”账户的超限情况。', ctx)
        self.assertFalse(audit['ok'])

    def test_audit_rejects_moonlight_when_savings_are_high(self):
        ctx = self._ctx()
        audit = self.m.audit_ai_output('## 管家开场\n这月账单一看就是个不折不扣的月光族。', ctx)
        self.assertFalse(audit['ok'])

    def test_audit_rejects_impulse_claim_with_zero_impulse(self):
        ctx = self._ctx()
        audit = self.m.audit_ai_output('## 一句忠告\n这冲动消费虽然能带来小确幸。', ctx)
        self.assertFalse(audit['ok'])

    def test_audit_allows_negated_high_risk_wording(self):
        ctx = self._ctx()
        audit = self.m.audit_ai_output('本月没有超限账户，也没有冲动消费记录。', ctx)
        self.assertTrue(audit['ok'], audit['issues'])

    def test_deterministic_fallback_matches_ledger(self):
        ctx = self._ctx()
        text = self.m.deterministic_report_text(ctx)
        self.assertIn('1000.00', text)
        self.assertIn('200.00', text)
        self.assertIn('800.00', text)
        self.assertTrue(self.m.audit_ai_output(text, ctx)['ok'])

    def test_audit_evaluation_set_has_zero_fact_conflicts(self):
        """22 条评测集：合规输出全部通过，可被证伪的输出全部拦截。"""
        ctx = self._ctx()
        cases = [
            ('本月收入 1000.00 元，支出 200.00 元，结余 800.00 元。', True),
            ('本月结余率 80.0%，处于比较健康的水平。', True),
            ('餐饮支出 200.00 元，占支出 100.0%。', True),
            ('所有账户均未设置月消费上限。', True),
            ('本期没有冲动消费记录。', True),
            ('账户总资产 0.00 元，净资产 0.00 元。', True),
            ('本期共 2 笔账单，其中 1 笔带备注。', True),
            ('本月支出 200.00 元，比上期多 200.00 元。', True),
            ('信用卡欠款 0.00 元。', True),
            ('餐饮是本期唯一的支出分类。', True),
            ('结余居然只剩个 7 毛几。', False),
            ('本月结余 4597.61 元。', False),
            ('这月账单一看就是个不折不扣的月光族。', False),
            ('建议关注“本人饭钱”账户的超限情况。', False),
            ('这冲动消费虽然能带来小确幸，但不明智。', False),
            ('餐饮每个月都在吃掉一块钱。', False),
            ('本月收入 9999.00 元。', False),
            ('本月结余率 20.0%。', False),
            ('净资产 5000.00 元。', False),
            ('信用卡欠款 300.00 元。', False),
            ('支出 200.00 元，结余 800.00 元，但结余率 20.0%。', False),
            ('本期 2 笔账单，其中冲动消费 1 笔。', False),
        ]
        failures = []
        for text, expected_ok in cases:
            result = self.m.audit_ai_output(text, ctx)
            if result['ok'] != expected_ok:
                failures.append((text, expected_ok, result['issues']))
        self.assertEqual(failures, [], f'{len(failures)} 条评测集不符合预期')

    # ---------- 需求 7：模型配置 ----------
    def test_model_config_roundtrip_and_masking(self):
        res = self.client.post('/api/model/config', json={
            'provider': 'openai', 'base_url': 'https://api.example.com/v1',
            'model': 'gpt-4o-mini', 'api_key': 'sk-secret-abcd1234',
            'temperature': 0.2, 'timeout': 60})
        self.assertEqual(res.status_code, 200, res.get_json())
        cfg = self.client.get('/api/model/config').get_json()
        self.assertEqual(cfg['provider'], 'openai')
        self.assertEqual(cfg['base_url'], 'https://api.example.com/v1')
        self.assertEqual(cfg['model'], 'gpt-4o-mini')
        self.assertTrue(cfg['has_key'])
        self.assertNotIn('sk-secret-abcd1234', str(cfg))
        self.assertEqual(cfg['api_key_masked'][-4:], '1234')
        self.assertEqual(cfg['source'], 'database')

    def test_model_config_rejects_local_provider_and_bad_url(self):
        # 本地模型已移除：只接受云端 OpenAI 兼容接口
        local = self.client.post('/api/model/config', json={'provider': 'ollama',
                                                            'base_url': 'http://127.0.0.1:11434',
                                                            'model': 'qwen2.5:3b'})
        self.assertEqual(local.status_code, 400)
        bad_url = self.client.post('/api/model/config', json={'base_url': 'ftp://x', 'model': 'm',
                                                              'api_key': 'sk-x'})
        self.assertEqual(bad_url.status_code, 400)
        no_url = self.client.post('/api/model/config', json={'model': 'm', 'api_key': 'sk-x'})
        self.assertEqual(no_url.status_code, 400)

    def test_model_config_requires_key_for_cloud(self):
        res = self.client.post('/api/model/config', json={
            'provider': 'openai', 'base_url': 'https://api.example.com', 'model': 'm'})
        self.assertEqual(res.status_code, 400)
        self.assertIn('API Key', res.get_json()['error'])

    def test_model_config_is_hot_reloaded_without_restart(self):
        self.client.post('/api/model/config', json={
            'base_url': 'https://api.example.com/v1', 'api_key': 'sk-first',
            'model': 'gpt-4o-mini', 'temperature': 0.3, 'timeout': 180})
        self.assertEqual(self.m.load_ai_config()['model'], 'gpt-4o-mini')
        self.client.post('/api/model/config', json={
            'base_url': 'https://api.example.com/v2', 'api_key': 'sk-first',
            'model': 'deepseek-chat', 'temperature': 0.5, 'timeout': 120})
        cfg = self.m.load_ai_config()
        self.assertEqual(cfg['model'], 'deepseek-chat')
        self.assertEqual(cfg['base_url'], 'https://api.example.com/v2')
        self.assertAlmostEqual(cfg['temperature'], 0.5)

    def test_saved_key_is_masked_and_kept_when_omitted(self):
        self.client.post('/api/model/config', json={
            'base_url': 'https://api.example.com/v1', 'model': 'm', 'api_key': 'sk-secret-abcd9999'})
        cfg = self.client.get('/api/model/config').get_json()
        self.assertTrue(cfg['has_key'])
        self.assertEqual(cfg['api_key_masked'][-4:], '9999')
        # 前端回显的是掩码，保存时不会把掩码回传，密钥保持不变
        res = self.client.post('/api/model/config', json={
            'base_url': 'https://api.example.com/v1', 'model': 'm2', 'temperature': 0.4})
        self.assertEqual(res.status_code, 200, res.get_json())
        cfg = self.client.get('/api/model/config').get_json()
        self.assertTrue(cfg['has_key'])
        self.assertEqual(cfg['api_key_masked'][-4:], '9999')
        self.assertEqual(cfg['model'], 'm2')

    def test_clear_key_empties_saved_key(self):
        self.client.post('/api/model/config', json={
            'base_url': 'https://api.example.com/v1', 'model': 'm', 'api_key': 'sk-secret-abcd9999'})
        res = self.client.post('/api/model/config', json={
            'base_url': 'https://api.example.com/v1', 'model': 'm',
            'api_key': '', 'clear_key': True})
        self.assertEqual(res.status_code, 200, res.get_json())
        self.assertFalse(self.client.get('/api/model/config').get_json()['has_key'])

    def test_model_test_reports_network_error_kind(self):
        res = self.client.post('/api/model/test', json={
            'base_url': 'http://127.0.0.1:1', 'model': 'deepseek-chat', 'api_key': 'sk-x'})
        data = res.get_json()
        self.assertFalse(data['ok'])
        self.assertEqual(data['kind'], 'network')

    def test_model_config_endpoints_are_not_404(self):
        for path in ('/api/model/config', '/api/config', '/api/settings'):
            self.assertEqual(self.client.get(path).status_code, 200, path)
            self.assertEqual(self.client.post(path, json={
                'base_url': 'https://api.example.com/v1', 'api_key': 'sk-x',
                'model': 'deepseek-chat'}).status_code, 200, path)

    def test_local_ollama_routes_are_gone(self):
        for path in ('/api/ollama/status', '/api/ollama/config'):
            self.assertEqual(self.client.get(path).status_code, 404, path)

    # ---------- 需求 9：SBTI 人格视觉 ----------
    def test_sbti_payload_exposes_type_and_state(self):
        for i in range(5):
            self.add_tx(100, tx_date=(date.today() - timedelta(days=i)).isoformat(),
                        impulse=1, category='购物', mood='happy')
        data = self.client.get('/api/lab/sbti').get_json()
        self.assertTrue(data['ready'])
        codes = {t['code'] for t in data['types']}
        self.assertIn(data['type']['state'], ('happy', 'calm', 'anxious'))
        self.assertIn(data['type']['code'], codes)
        self.assertEqual(len(data['top']), 3)

    def test_sbti_refuses_to_judge_on_too_few_records(self):
        """只有一两笔账单时不能下人格结论。"""
        self.add_tx(100, tx_date=date.today().isoformat(), category='购物')
        data = self.client.get('/api/lab/sbti').get_json()
        self.assertFalse(data['ready'])
        self.assertIsNone(data['type'])
        self.assertEqual(data['expense_count'], 1)
        self.assertEqual(data['need'], self.m.SBTI_MIN_EXPENSE_COUNT)
        self.assertEqual(len(data['dimensions']), 15)

    def test_sbti_catalog_exposes_all_27_types(self):
        data = self.client.get('/api/lab/sbti').get_json()
        self.assertEqual(len(data['types']), 27)
        codes = {t['code'] for t in data['types']}
        for code in ('CTRL', 'ATM-er', 'Dior-s', 'BOSS', 'GOGO', 'WOC!', 'THIN-K',
                     'SHIT', 'POOR', 'MONK', 'IMSB', 'SOLO', 'FUCK', 'DEAD', 'IMFW',
                     'HHHH', 'DRUNK'):
            self.assertIn(code, codes)
        for item in data['types']:
            for field in ('name', 'tagline', 'desc', 'rarity', 'rarity_label', 'share'):
                self.assertTrue(item[field], field)
            self.assertEqual(len(item['traits']), 3)
            # 25 个标准型必须有 15 位模式串；两个特殊型没有
            if item['special']:
                self.assertEqual(item['pattern'], '')
            else:
                self.assertEqual(len(item['pattern'].replace('-', '')), 15)

    def test_sbti_dimensions_are_traceable_to_ledger_signals(self):
        for i in range(5):
            self.add_tx(100, tx_date=(date.today() - timedelta(days=i)).isoformat(),
                        category='购物')
        data = self.client.get('/api/lab/sbti').get_json()
        self.assertEqual(len(data['dimensions']), 15)
        self.assertEqual([d['key'] for d in data['dimensions']],
                         ['S1', 'S2', 'S3', 'E1', 'E2', 'E3', 'A1', 'A2', 'A3',
                          'Ac1', 'Ac2', 'Ac3', 'So1', 'So2', 'So3'])
        for dim in data['dimensions']:
            self.assertIn(dim['level'], ('L', 'M', 'H'))
            # 每一维都要能说清「用哪个信号推出来的」
            self.assertTrue(dim['proxy'], dim['key'])
            self.assertTrue(dim['evidence'], dim['key'])
        self.assertEqual(len(data['models']), 5)

    def test_sbti_art_assets_exist_for_every_type(self):
        """27 种人格都必须有官方角色图与结果卡，缺一张就会在界面上开天窗。"""
        import json
        art_dir = os.path.join(ROOT, 'static', 'sbti')
        with open(os.path.join(art_dir, 'art.json'), encoding='utf-8') as fh:
            art = json.load(fh)['types']
        self.assertEqual(len(art), 27)
        for code, meta in art.items():
            self.assertTrue(os.path.getsize(os.path.join(art_dir, 'face', meta['face'])), code)
            self.assertTrue(os.path.getsize(os.path.join(art_dir, 'card', meta['card'])), code)

        js = open(os.path.join(ROOT, 'static', 'js', 'sbti-art.js'), encoding='utf-8').read()
        for code in art:
            self.assertIn(f"'{code}':", js, code)
        lab = open(os.path.join(ROOT, 'templates', 'lab.html'), encoding='utf-8').read()
        self.assertIn('sbti-art.js', lab)
        for emoji in ('🐼', '🐱', '🦊', '🧊', '🌌'):
            self.assertNotIn(emoji, lab)

    # ---------- UX-01：拖拽越界反馈 ----------
    def test_drag_out_of_grid_has_toast_and_live_region(self):
        base = open(os.path.join(ROOT, 'templates', 'base.html'), encoding='utf-8').read()
        self.assertIn('toastHost', base)
        self.assertIn('aria-live', base)
        self.assertIn('id="srLive"', base)
        js = open(os.path.join(ROOT, 'static', 'js', 'accounts.js'), encoding='utf-8').read()
        self.assertIn('已取消排序：请把卡片放到网格内', js)
        self.assertIn('cancelled', js)
        self.assertIn("e.key !== 'Escape'", js)


if __name__ == '__main__':
    unittest.main()
