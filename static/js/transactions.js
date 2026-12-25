let txList = [];
let txMeta = { categories: [], expense_categories: [], income_categories: [], accounts: [], moods: [] };
let txPeriod = 'month';
let txPage = 1;
let txPageSize = 20;
let txPages = 0;
let txTotal = 0;
let txSearchTimer = null;
let txCategoryCache = [];
let categoryEditId = null;
let txSelected = new Set();
let importFile = null;
let importPreviewData = null;
let importBusy = false;

const TX_SOURCE_LABELS = { wechat: '微信', alipay: '支付宝' };
const byId = id => document.getElementById(id);

/* 用本地时间做日期加减，避免 toISOString 的 UTC 偏移导致跨天跨月差一天 */
function txAddDays(iso, delta) {
  const [y, m, d] = iso.split('-').map(Number);
  const dt = new Date(y, m - 1, d + delta);
  const p = n => String(n).padStart(2, '0');
  return `${dt.getFullYear()}-${p(dt.getMonth() + 1)}-${p(dt.getDate())}`;
}

function txAddMonths(ym, delta) {
  const [y, m] = ym.split('-').map(Number);
  const dt = new Date(y, m - 1 + delta, 1);
  return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}`;
}

function txShiftPeriod(delta) {
  if (txPeriod === 'day') {
    byId('txDay').value = txAddDays(byId('txDay').value || dateToday(), delta);
  } else {
    byId('txMonth').value = txAddMonths(byId('txMonth').value || currentMonth(), delta);
  }
  txPage = 1;
  loadTransactions();
}

function txPeriodValue(period) {
  return period === 'day'
    ? (byId('txDay').value || dateToday())
    : (byId('txMonth').value || currentMonth());
}

function txPeriodParams() {
  const params = new URLSearchParams();
  if (txPeriod === 'day') params.set('day', txPeriodValue('day'));
  else params.set('month', txPeriodValue('month'));
  const kind = byId('txKind').value;
  if (kind) params.set('kind', kind);
  const category = byId('txCategoryFilter').value;
  if (category) params.set('category', category);
  const search = byId('txSearch').value.trim();
  if (search) params.set('search', search);
  return params;
}

/* 筛选条件写进 URL：刷新、分享、前进后退都能恢复同一个视图 */
function txSyncUrl() {
  const params = txPeriodParams();
  params.set('period', txPeriod);
  params.set('page', String(txPage));
  params.set('page_size', String(txPageSize));
  try {
    history.replaceState(null, '', location.pathname + '?' + params.toString());
  } catch (e) { /* 某些环境下 replaceState 不可用，忽略即可 */ }
}

function txReadUrl() {
  const params = new URLSearchParams(location.search);
  if (!params.toString()) return;
  if (params.get('period') === 'day') {
    txPeriod = 'day';
    if (params.get('day')) byId('txDay').value = params.get('day');
  } else if (params.get('month')) {
    byId('txMonth').value = params.get('month');
  }
  if (params.get('kind')) byId('txKind').value = params.get('kind');
  if (params.get('category')) {
    const value = params.get('category');
    const filter = byId('txCategoryFilter');
    if (![...filter.options].some(o => o.value === value)) {
      const opt = document.createElement('option');
      opt.value = value;
      opt.textContent = value;
      filter.appendChild(opt);
    }
    filter.value = value;
  }
  if (params.get('search')) byId('txSearch').value = params.get('search');
  const size = Number(params.get('page_size'));
  if ([10, 20, 50, 100].includes(size)) txPageSize = size;
  const page = Number(params.get('page'));
  if (page > 0) txPage = page;
}

async function initTransactions() {
  const openCategoriesFromUrl = new URLSearchParams(location.search).get('openCategories') === '1';
  txMeta = await api('/api/meta');
  byId('txMonth').value = currentMonth();
  byId('txDay').value = dateToday();
  byId('txDate').value = dateToday();

  fillTxMoods();
  fillTxCategories();
  fillTxAccounts();
  fillTxCategoryFilter();

  let saved = 'month';
  try { saved = localStorage.getItem('ledger.transactions.period') || 'month'; } catch (e) {}
  setTxPeriod(saved === 'day' ? 'day' : 'month', false);
  txReadUrl();
  byId('txPageSize').value = String(txPageSize);

  byId('txPeriodSwitch').addEventListener('click', e => {
    const btn = e.target.closest('button[data-period]');
    if (!btn || btn.dataset.period === txPeriod) return;
    txPage = 1;
    setTxPeriod(btn.dataset.period);
  });
  byId('txMonth').addEventListener('change', () => { txPage = 1; loadTransactions(); });
  byId('txDay').addEventListener('change', () => { txPage = 1; loadTransactions(); });
  byId('txPrevPeriod').addEventListener('click', () => txShiftPeriod(-1));
  byId('txNextPeriod').addEventListener('click', () => txShiftPeriod(1));
  byId('txKind').addEventListener('change', () => { txPage = 1; loadTransactions(); });
  byId('txCategoryFilter').addEventListener('change', () => { txPage = 1; loadTransactions(); });
  byId('txSearch').addEventListener('input', () => {
    clearTimeout(txSearchTimer);
    txSearchTimer = setTimeout(() => { txPage = 1; loadTransactions(); }, 300);
  });
  byId('txPageSize').addEventListener('change', () => {
    txPageSize = Number(byId('txPageSize').value) || 20;
    txPage = 1;
    loadTransactions();
  });
  byId('txPrev').addEventListener('click', () => txGotoPage(txPage - 1));
  byId('txNext').addEventListener('click', () => txGotoPage(txPage + 1));
  byId('txPages').addEventListener('click', e => {
    const btn = e.target.closest('button[data-page]');
    if (btn) txGotoPage(Number(btn.dataset.page));
  });
  byId('txForm').addEventListener('submit', saveTx);
  byId('txMoodChips').addEventListener('click', e => {
    const chip = e.target.closest('.mood-chip');
    if (!chip) return;
    setTxMood(byId('txMood').value === chip.dataset.mood ? '' : chip.dataset.mood);
  });
  byId('txAccount').addEventListener('change', txAccountChanged);
  byId('txCategory').addEventListener('change', () => byId('txCategoryHint').classList.add('hidden'));
  byId('txTime').addEventListener('change', () => {
    const value = byId('txTime').value;
    if (value) byId('txDate').value = value.slice(0, 10);
  });
  byId('txDate').addEventListener('change', () => {
    const day = byId('txDate').value;
    const time = byId('txTime');
    if (day && time.value) time.value = day + time.value.slice(10);
  });
  byId('categoryAddForm').addEventListener('submit', addCategory);
  byId('importFile').addEventListener('change', onImportFileChange);
  byId('txSelectAll').addEventListener('change', e => toggleAllTx(e.target.checked));

  syncTxPeriodUi();
  await loadTransactions();

  // loadTransactions 会把筛选条件同步进 URL，所以这里用进入页面时记住的标记
  if (openCategoriesFromUrl) openCategoryModal();
}

function txGotoPage(page) {
  if (!txPages) return;
  const target = Math.min(Math.max(1, page), txPages);
  if (target === txPage) return;
  txPage = target;
  loadTransactions();
  window.scrollTo({ top: 0, behavior: 'smooth' });
}

function fillTxMoods() {
  byId('txMoodChips').innerHTML = (txMeta.moods || []).map(m =>
    `<button type="button" class="mood-chip" data-mood="${m.key}" title="${escapeHtml(m.label)}">
      <span class="emoji">${m.emoji}</span>${escapeHtml(m.label)}
    </button>`).join('');
  syncMoodChips();
}

function setTxMood(key) {
  byId('txMood').value = key || '';
  syncMoodChips();
}

function syncMoodChips() {
  const active = byId('txMood').value;
  document.querySelectorAll('#txMoodChips .mood-chip').forEach(chip => {
    chip.classList.toggle('active', chip.dataset.mood === active);
  });
}

function syncTxPeriodUi() {
  document.querySelectorAll('#txPeriodSwitch button[data-period]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.period === txPeriod);
  });
  byId('txMonth').classList.toggle('hidden', txPeriod !== 'month');
  byId('txDay').classList.toggle('hidden', txPeriod !== 'day');
  const prevLabel = txPeriod === 'day' ? '上一天' : '上一月';
  const nextLabel = txPeriod === 'day' ? '下一天' : '下一月';
  byId('txPrevPeriod').title = prevLabel;
  byId('txPrevPeriod').setAttribute('aria-label', prevLabel);
  byId('txNextPeriod').title = nextLabel;
  byId('txNextPeriod').setAttribute('aria-label', nextLabel);
}

function setTxPeriod(period, reload = true) {
  txPeriod = period === 'day' ? 'day' : 'month';
  try { localStorage.setItem('ledger.transactions.period', txPeriod); } catch (e) {}
  if (txPeriod === 'day' && !byId('txDay').value) byId('txDay').value = dateToday();
  syncTxPeriodUi();
  if (reload) loadTransactions();
}

/* 分类下拉：默认不选，只显示占位项 */
function fillTxCategories(preferred) {
  const sel = byId('txCategory');
  const current = preferred !== undefined ? preferred : sel.value;
  const names = (txMeta.categories || []).map(c => c.name);
  sel.innerHTML = '<option value="">请选择分类</option>' + names.map(n =>
    `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join('');
  if (current && !names.includes(current)) {
    const opt = document.createElement('option');
    opt.value = current;
    opt.textContent = current;
    sel.appendChild(opt);
  }
  sel.value = current || '';
}

/* 账户下拉：默认不选，只显示占位项；不再提供「不关联账户」 */
function fillTxAccounts(preferred) {
  const sel = byId('txAccount');
  const current = preferred !== undefined ? preferred : sel.value;
  const accounts = txMeta.accounts || [];
  sel.innerHTML = '<option value="">请选择账户</option>' + accounts.map(a =>
    `<option value="${a.id}">${escapeHtml(a.bank + ' · ' + a.card_name)}${a.card_type === 'credit' ? '（信用卡）' : ''}</option>`
  ).join('');
  if (current && !accounts.some(a => String(a.id) === String(current))) {
    const opt = document.createElement('option');
    opt.value = String(current);
    opt.textContent = '原账户（不可用）';
    sel.appendChild(opt);
  }
  sel.value = current || '';
}

function fillTxCategoryFilter(preferred) {
  const sel = byId('txCategoryFilter');
  const current = preferred !== undefined ? preferred : sel.value;
  const names = (txMeta.categories || []).map(c => c.name);
  sel.innerHTML = '<option value="">全部分类</option>' + names.map(n =>
    `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join('');
  if (current && !names.includes(current)) {
    const opt = document.createElement('option');
    opt.value = current;
    opt.textContent = current;
    sel.appendChild(opt);
  }
  sel.value = current || '';
}

/* 选择账户后回显该账户关联的分类；用户仍可手动改选分类 */
function txAccountChanged() {
  const aid = byId('txAccount').value;
  const hint = byId('txCategoryHint');
  const acc = (txMeta.accounts || []).find(a => String(a.id) === String(aid));
  if (!acc) {
    hint.classList.add('hidden');
    return;
  }
  if (acc.category_name) {
    const sel = byId('txCategory');
    if (![...sel.options].some(o => o.value === acc.category_name)) {
      const opt = document.createElement('option');
      opt.value = acc.category_name;
      opt.textContent = acc.category_name;
      sel.appendChild(opt);
    }
    sel.value = acc.category_name;
    hint.textContent = `已按账户「${acc.bank} · ${acc.card_name}」回显分类「${acc.category_name}」，仍可手动改选`;
    hint.classList.remove('hidden');
  } else {
    hint.textContent = `账户「${acc.bank} · ${acc.card_name}」尚未关联分类，请手动选择分类（可到银行卡管理补充）`;
    hint.classList.remove('hidden');
  }
}

async function loadTransactions() {
  txSelected.clear();
  try {
    const params = txPeriodParams();
    params.set('page', String(txPage));
    params.set('page_size', String(txPageSize));
    const data = await api('/api/transactions?' + params.toString());
    txList = data.items || [];
    txTotal = data.total || 0;
    txPages = data.pages || 0;
    if (data.page && data.page !== txPage) txPage = data.page;

    const exportParams = new URLSearchParams();
    if (txPeriod === 'day') exportParams.set('day', txPeriodValue('day'));
    else exportParams.set('month', txPeriodValue('month'));
    if (byId('txKind').value) exportParams.set('kind', byId('txKind').value);
    if (byId('txCategoryFilter').value) exportParams.set('category', byId('txCategoryFilter').value);
    byId('txExport').href = '/api/export?' + exportParams.toString();

    renderTransactions(data);
    txSyncUrl();
  } catch (e) {
    alert(e.message);
  }
}

function txPageButtons(page, pages) {
  const out = [];
  const add = (p, label, active) => out.push(
    `<button type="button" class="tx-page${active ? ' active' : ''}" data-page="${p}"` +
    `${active ? ' aria-current="page"' : ''}>${escapeHtml(String(label))}</button>`);
  if (pages <= 7) {
    for (let p = 1; p <= pages; p++) add(p, p, p === page);
    return out.join('');
  }
  add(1, 1, page === 1);
  if (page > 3) out.push('<span class="tx-gap">…</span>');
  for (let p = Math.max(2, page - 1); p <= Math.min(pages - 1, page + 1); p++) add(p, p, p === page);
  if (page < pages - 2) out.push('<span class="tx-gap">…</span>');
  add(pages, pages, page === pages);
  return out.join('');
}

function txDateCell(t) {
  const clock = t.tx_time ? ` <span class="tx-clock">${escapeHtml(String(t.tx_time).slice(11, 19))}</span>` : '';
  return `<div class="tx-date-main">${escapeHtml(t.tx_date)}${clock}</div>
    <div class="tx-time" title="创建时间">记录 ${escapeHtml(t.created_at_local || '—')}</div>`;
}

function txPartyCell(t) {
  const cp = t.counterparty || '';
  const goods = t.goods || '';
  if (!cp && !goods) return '<span class="tx-dash">—</span>';
  return `${cp ? `<div class="tx-primary">${escapeHtml(cp)}</div>` : ''}${goods ? `<div class="tx-secondary" title="${escapeHtml(goods)}">${escapeHtml(goods)}</div>` : ''}`;
}

function txAccountCell(t) {
  const main = t.bank ? `${t.bank} · ${t.card_name}` : (t.account || '—');
  const sub = t.payment_method
    ? `<div class="tx-secondary" title="${escapeHtml(t.payment_method)}">${escapeHtml(t.payment_method)}</div>`
    : '';
  return `<div class="tx-primary">${escapeHtml(main)}</div>${sub}`;
}

function txStatusCell(t) {
  const source = TX_SOURCE_LABELS[t.source] || '';
  const bits = [];
  if (source) bits.push(`<span class="tx-source tx-source-${t.source}">${source}</span>`);
  if (t.status) bits.push(`<span class="tx-status-text" title="${escapeHtml(t.status)}">${escapeHtml(t.status)}</span>`);
  return bits.length ? `<div class="tx-status-cell">${bits.join('')}</div>` : '<span class="tx-dash">—</span>';
}

function renderTransactions(data) {
  const body = byId('txRows');
  const empty = byId('txEmpty');
  empty.classList.toggle('hidden', txTotal > 0);
  const filtered = !!(byId('txKind').value || byId('txCategoryFilter').value || byId('txSearch').value.trim());
  empty.textContent = filtered
    ? '没有符合当前筛选条件的账单，试试放宽条件'
    : (txPeriod === 'day' ? '当日没有账单记录' : '本月没有账单记录');

  body.innerHTML = txList.map(t => {
    const mood = (txMeta.moods || []).find(m => m.key === t.mood);
    const moodHtml = mood ? `<span class="tx-mood" title="${escapeHtml(mood.label)}">${mood.emoji}</span>` : '';
    const impulseHtml = t.impulse ? '<span class="tx-impulse" title="冲动消费">冲动</span>' : '';
    return `<tr>
    <td class="tx-check-col"><input type="checkbox" class="tx-select" data-id="${t.id}" aria-label="选择这笔账单" onchange="toggleTxSelect(${t.id}, this.checked)"></td>
    <td>${txDateCell(t)}</td>
    <td>${t.kind === 'income' ? '收入' : '支出'}</td>
    <td>${moodHtml}${escapeHtml(t.category)}${impulseHtml}</td>
    <td class="tx-party-cell">${txPartyCell(t)}</td>
    <td class="num ${t.kind === 'income' ? 'green' : 'red'}">${t.kind === 'income' ? '+' : '-'}${money(t.amount)}</td>
    <td class="tx-account-cell">${txAccountCell(t)}</td>
    <td class="tx-status-col">${txStatusCell(t)}</td>
    <td class="tx-note-cell">${t.note ? escapeHtml(t.note) : '<span class="tx-dash">—</span>'}</td>
    <td><div class="td-actions">
      <button class="icon-btn is-func" title="编辑账单" aria-label="编辑账单" onclick="editTx(${t.id})">${ACT_ICON.edit}</button>
      <button class="icon-btn is-danger" title="删除账单" aria-label="删除账单" onclick="deleteTx(${t.id})">${ACT_ICON.del}</button>
    </div></td>
  </tr>`;
  }).join('');

  byId('txSummary').textContent =
    `${txPeriod === 'day' ? '当日' : '本月'} · 共 ${txTotal} 笔 · 收入 ${money(data.income)} · 支出 ${money(data.expense)} · 结余 ${money(data.income - data.expense)}`;

  const pager = byId('txPager');
  pager.classList.toggle('hidden', txTotal === 0);
  byId('txPageInfo').textContent = txTotal
    ? `第 ${txPage} / ${txPages} 页 · 本页 ${txList.length} 条 · 共 ${txTotal} 条`
    : '';
  byId('txPages').innerHTML = txTotal ? txPageButtons(txPage, txPages) : '';
  byId('txPrev').disabled = txPage <= 1;
  byId('txNext').disabled = txPage >= txPages;
  syncTxSelectionUi();
}

/* ============================================================
   批量处理：勾选当页账单后批量改分类 / 账户 / 类型或删除
   ============================================================ */

function toggleTxSelect(id, checked) {
  if (checked) txSelected.add(id);
  else txSelected.delete(id);
  syncTxSelectionUi();
}

function toggleAllTx(checked) {
  if (checked) txList.forEach(t => txSelected.add(t.id));
  else txSelected.clear();
  syncTxSelectionUi();
}

function clearTxSelection() {
  txSelected.clear();
  syncTxSelectionUi();
}

function syncTxSelectionUi() {
  const pageIds = new Set(txList.map(t => t.id));
  for (const id of [...txSelected]) {
    if (!pageIds.has(id)) txSelected.delete(id);
  }
  document.querySelectorAll('#txRows .tx-select').forEach(cb => {
    cb.checked = txSelected.has(Number(cb.dataset.id));
  });
  const allBox = byId('txSelectAll');
  const total = txList.length;
  allBox.disabled = total === 0;
  allBox.checked = total > 0 && txSelected.size === total;
  allBox.indeterminate = txSelected.size > 0 && txSelected.size < total;
  const count = txSelected.size;
  byId('txBatchBar').classList.toggle('hidden', count === 0);
  byId('txBatchCount').textContent = String(count);
}

async function batchDeleteTransactions() {
  if (!txSelected.size) return;
  const ids = [...txSelected];
  if (!confirm(`确认批量删除选中的 ${ids.length} 笔账单？自动管理账户的余额 / 信用卡欠款会同步撤销这些记录。`)) return;
  try {
    const data = await api('/api/transactions/batch-delete', {
      method: 'POST',
      body: JSON.stringify({ ids }),
    });
    toast(`已批量删除 ${data.deleted} 笔账单`);
    await loadTransactions();
  } catch (err) {
    alert(err.message);
  }
}

function openTxForm(t = null) {
  if (!(txMeta.categories || []).length) {
    toast('还没有分类，请先添加一个分类', 'warn', 3200);
    openCategoryModal();
    return;
  }
  if (!(txMeta.accounts || []).length) {
    toast('还没有可用账户，请先到「银行卡管理」添加账户并关联分类', 'warn', 3800);
    return;
  }
  byId('txForm').reset();
  byId('txId').value = t?.id || '';
  byId('txModalTitle').textContent = t ? '编辑账单' : '新增账单';
  byId('txType').value = t?.kind || 'expense';
  byId('txAmount').value = t?.amount ?? '';
  byId('txDate').value = t?.tx_date || (txPeriod === 'day' ? txPeriodValue('day') : dateToday());
  byId('txTime').value = t?.tx_time ? String(t.tx_time).replace(' ', 'T').slice(0, 19) : '';
  byId('txNote').value = t?.note || '';
  byId('txCounterparty').value = t?.counterparty || '';
  byId('txGoods').value = t?.goods || '';
  byId('txPaymentMethod').value = t?.payment_method || '';
  byId('txStatus').value = t?.status || '';
  byId('txTradeNo').value = t?.trade_no || '';
  byId('txMerchantNo').value = t?.merchant_no || '';
  setTxMood(t?.mood || '');
  byId('txImpulse').checked = !!t?.impulse;
  byId('txCategoryHint').classList.add('hidden');

  const sourceLabel = TX_SOURCE_LABELS[t?.source] || '';
  const badge = byId('txSourceBadge');
  badge.textContent = sourceLabel ? sourceLabel + '流水' : '';
  badge.classList.toggle('hidden', !sourceLabel);

  // 新增时分类 / 账户都保持未选择；编辑时回显原值
  fillTxCategories(t?.category || '');
  fillTxAccounts(t?.account_id ? String(t.account_id) : '');
  if (t?.account_id && byId('txAccount').value === '') {
    const opt = document.createElement('option');
    opt.value = String(t.account_id);
    opt.textContent = (t.account || '原账户') + '（不可用）';
    byId('txAccount').appendChild(opt);
    byId('txAccount').value = String(t.account_id);
  }
  openModal('txModal');
}

function editTx(id) {
  openTxForm(txList.find(t => t.id === id));
}

async function saveTx(e) {
  e.preventDefault();
  const id = byId('txId').value;
  const category = byId('txCategory').value;
  const accountId = byId('txAccount').value;
  if (!byId('txAmount').value || Number(byId('txAmount').value) <= 0) {
    toast('请输入大于 0 的金额', 'warn');
    byId('txAmount').focus();
    return;
  }
  if (!category) {
    toast('请选择分类', 'warn');
    byId('txCategory').focus();
    return;
  }
  if (!accountId) {
    toast('请选择账户', 'warn');
    byId('txAccount').focus();
    return;
  }
  const d = {
    kind: byId('txType').value,
    amount: Number(byId('txAmount').value),
    category,
    account_id: Number(accountId),
    tx_date: byId('txDate').value,
    tx_time: byId('txTime').value || '',
    note: byId('txNote').value,
    mood: byId('txMood').value || '',
    impulse: byId('txImpulse').checked ? 1 : 0,
    counterparty: byId('txCounterparty').value,
    goods: byId('txGoods').value,
    payment_method: byId('txPaymentMethod').value,
    status: byId('txStatus').value,
    trade_no: byId('txTradeNo').value,
    merchant_no: byId('txMerchantNo').value,
  };
  try {
    await api(id ? `/api/transactions/${id}` : '/api/transactions', {
      method: id ? 'PUT' : 'POST',
      body: JSON.stringify(d),
    });
    closeModal('txModal');
    // 保存后把筛选切到这笔账单所属的日期 / 月份，避免"保存后看不见"
    if (txPeriod === 'day') byId('txDay').value = d.tx_date;
    else byId('txMonth').value = d.tx_date.slice(0, 7);
    txPage = 1;
    await loadTransactions();
  } catch (err) {
    alert(err.message);
  }
}

async function deleteTx(id) {
  if (!confirm('确认删除这笔账单？自动管理账户的余额会同步撤销这笔记录。')) return;
  try {
    await api(`/api/transactions/${id}`, { method: 'DELETE' });
    await loadTransactions();
  } catch (e) {
    alert(e.message);
  }
}

/* ============================================================
   分类管理
   ============================================================ */

function categoryUsageText(c) {
  const bits = [];
  if (c.tx_count) bits.push(`${c.tx_count} 笔账单`);
  if (c.account_count) bits.push(`${c.account_count} 个关联账户`);
  return bits.length ? bits.join(' · ') : '未使用';
}

async function txLoadCategoryCache() {
  const data = await api('/api/categories');
  txCategoryCache = data.items || [];
  renderCategoryList();
}

async function openCategoryModal() {
  categoryEditId = null;
  byId('categoryNewName').value = '';
  openModal('categoryModal');
  try {
    await txLoadCategoryCache();
  } catch (e) {
    alert(e.message);
  }
}

function renderCategoryList() {
  const host = byId('categoryList');
  const empty = byId('categoryEmpty');
  empty.classList.toggle('hidden', txCategoryCache.length > 0);
  host.innerHTML = txCategoryCache.map(c => {
    if (String(categoryEditId) === String(c.id)) {
      return `<div class="cat-row is-editing" data-id="${c.id}">
        <input class="cat-edit-input" id="catEditInput-${c.id}" maxlength="24" value="${escapeHtml(c.name)}" aria-label="分类名称">
        <div class="cat-row-actions">
          <button type="button" class="btn btn-primary btn-tiny" onclick="saveCategoryEdit(${c.id})">保存</button>
          <button type="button" class="btn btn-secondary btn-tiny" onclick="cancelCategoryEdit()">取消</button>
        </div>
      </div>`;
    }
    return `<div class="cat-row" data-id="${c.id}">
      <div class="cat-row-main"><b>${escapeHtml(c.name)}</b><small>${escapeHtml(categoryUsageText(c))}</small></div>
      <div class="cat-row-actions">
        <button type="button" class="btn btn-secondary btn-tiny" onclick="startCategoryEdit(${c.id})">重命名</button>
        <button type="button" class="btn btn-ghost btn-tiny cat-del" onclick="deleteCategory(${c.id})">删除</button>
      </div>
    </div>`;
  }).join('');
  if (categoryEditId) {
    const input = byId(`catEditInput-${categoryEditId}`);
    if (input) { input.focus(); input.select(); }
  }
}

/* 分类增删改后刷新分类缓存、meta（下拉选项）和当前账单列表 */
async function syncCategoryChanges(reloadList = true) {
  const keepFilter = byId('txCategoryFilter').value;
  await txLoadCategoryCache();
  txMeta = await api('/api/meta');
  fillTxCategories(byId('txCategory').value);
  fillTxAccounts(byId('txAccount').value);
  fillTxCategoryFilter(keepFilter);
  if (reloadList) await loadTransactions();
}

async function addCategory(e) {
  e.preventDefault();
  const input = byId('categoryNewName');
  const name = input.value.trim();
  if (!name) {
    toast('请输入分类名称', 'warn');
    return;
  }
  try {
    await api('/api/categories', { method: 'POST', body: JSON.stringify({ name }) });
    input.value = '';
    toast(`已添加分类「${name}」`);
    await syncCategoryChanges(false);
  } catch (err) {
    alert(err.message);
  }
}

function startCategoryEdit(id) {
  categoryEditId = id;
  renderCategoryList();
}

function cancelCategoryEdit() {
  categoryEditId = null;
  renderCategoryList();
}

async function saveCategoryEdit(id) {
  const input = byId(`catEditInput-${id}`);
  if (!input) return;
  const name = input.value.trim();
  if (!name) {
    alert('分类名称不能为空');
    input.focus();
    return;
  }
  try {
    await api(`/api/categories/${id}`, { method: 'PUT', body: JSON.stringify({ name }) });
    categoryEditId = null;
    toast(`已重命名为「${name}」`);
    await syncCategoryChanges(true);
  } catch (err) {
    alert(err.message);
  }
}

async function deleteCategory(id) {
  const item = txCategoryCache.find(c => c.id === id);
  if (!item) return;
  if (!confirm(`确认删除分类「${item.name}」？只有未被账单或账户使用的分类才能删除。`)) return;
  try {
    await api(`/api/categories/${id}`, { method: 'DELETE' });
    toast(`已删除分类「${item.name}」`);
    await syncCategoryChanges(true);
  } catch (err) {
    alert(err.message);
  }
}

/* ============================================================
   导入微信 / 支付宝流水
   ============================================================ */

function openImportModal() {
  if (!(txMeta.categories || []).length) {
    toast('还没有分类，请先添加一个分类，再导入流水', 'warn', 3400);
    openCategoryModal();
    return;
  }
  importFile = null;
  importPreviewData = null;
  importBusy = false;
  byId('importFile').value = '';
  byId('importPreview').classList.add('hidden');
  byId('importPreview').innerHTML = '';
  setImportStatus('', '');
  byId('importConfirm').disabled = true;
  byId('importConfirm').textContent = '确认导入';
  openModal('importModal');
}

function setImportStatus(text, kind) {
  const box = byId('importStatus');
  box.className = 'import-status' + (text ? ' ' + (kind || '') : ' hidden');
  box.textContent = text || '';
}

async function importRequest(file, preview) {
  const form = new FormData();
  form.append('file', file);
  if (preview) form.append('preview', '1');
  const res = await fetch('/api/transactions/import', { method: 'POST', body: form });
  if (res.status === 401) {
    location.href = loginUrl();
    throw new Error('登录状态已失效，请重新输入密码');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || `导入失败（${res.status}）`);
    err.data = data;
    throw err;
  }
  return data;
}

async function onImportFileChange(e) {
  const file = e.target.files[0];
  importFile = file || null;
  importPreviewData = null;
  byId('importConfirm').disabled = true;
  byId('importConfirm').textContent = '确认导入';
  byId('importPreview').classList.add('hidden');
  byId('importPreview').innerHTML = '';
  if (!file) {
    setImportStatus('', '');
    return;
  }
  const ext = (file.name.split('.').pop() || '').toLowerCase();
  if (ext === 'xls') {
    setImportStatus('暂不支持旧版 .xls，请在 Excel 中另存为 .xlsx 或 .csv 后再上传', 'err');
    return;
  }
  if (!['xlsx', 'csv'].includes(ext)) {
    setImportStatus('仅支持 .xlsx 或 .csv 格式的微信 / 支付宝账单', 'err');
    return;
  }
  setImportStatus('正在解析账单并匹配账户…', 'busy');
  try {
    const data = await importRequest(file, true);
    importPreviewData = data;
    setImportStatus('', '');
    renderImportPreview(data);
  } catch (err) {
    if (err.data && 'can_import' in err.data) {
      importPreviewData = err.data;
      renderImportPreview(err.data);
      setImportStatus(err.message, 'err');
    } else {
      setImportStatus(err.message, 'err');
    }
  }
}

function renderImportPreview(data) {
  const box = byId('importPreview');
  box.classList.remove('hidden');
  const chips = [
    `<span class="imp-chip is-ok">可导入 ${Number(data.importable) || 0} 笔</span>`,
    data.duplicates ? `<span class="imp-chip">重复跳过 ${data.duplicates} 笔</span>` : '',
    data.skipped_neutral ? `<span class="imp-chip">不计收支跳过 ${data.skipped_neutral} 笔</span>` : '',
    data.skipped_zero ? `<span class="imp-chip">0 元跳过 ${data.skipped_zero} 笔</span>` : '',
  ].filter(Boolean).join('');
  let html = `<div class="imp-head">
    <div><b>${escapeHtml(data.source_label || '')}流水</b><small>识别 ${Number(data.total) || 0} 条记录</small></div>
    <div class="imp-chips">${chips}</div>
  </div>`;

  const blockers = [];
  (data.unmatched || []).forEach(u => blockers.push(
    `<li>支付方式「${escapeHtml(u.payment_method)}」有 ${u.count} 笔无法关联已有账户</li>`));
  (data.ambiguous || []).forEach(u => blockers.push(
    `<li>支付方式「${escapeHtml(u.payment_method)}」的卡号尾号同时对应多个账户：${escapeHtml((u.candidates || []).join('、'))}（${u.count} 笔），无法唯一确定</li>`));
  (data.unclassified || []).forEach(u => blockers.push(
    `<li>账户「${escapeHtml(u.account)}」尚未关联分类，有 ${u.count} 笔无法归类</li>`));

  if (blockers.length) {
    html += `<div class="imp-block is-block">
      <b>暂时无法导入，请先处理以下问题：</b>
      <ul>${blockers.join('')}</ul>
      <p>带卡号的方式按括号内 4 位尾号匹配账户；尾号重复时用支付方式里的银行名区分，仍无法唯一确定会在此列出候选账户，请先到「银行卡管理」停用或修改其中一个账户。花呗等无卡号方式需有对应名称账户，或先在银行卡管理添加支付宝 / 微信钱包账户；并给账户选择关联分类。处理后重新选择文件即可。</p>
    </div>`;
  } else if (!data.importable) {
    html += `<div class="imp-block is-info"><b>没有可导入的新记录</b><p>可能这些流水之前已经导入过，或者全部为不计收支 / 0 元记录。</p></div>`;
  } else {
    html += `<div class="imp-block is-ok"><b>匹配完成</b><p>将导入 ${data.importable} 笔；分类会按所关联账户的分类自动填入，入库后仍可逐笔编辑。</p></div>`;
  }

  const rows = (data.items || []).filter(it => !it.error);
  if (rows.length) {
    const shown = rows.slice(0, 10);
    html += `<div class="imp-table-wrap">
      <table class="imp-table">
        <thead><tr><th>交易时间</th><th>交易对方 / 商品</th><th>收/支</th><th>金额</th><th>账户</th><th>分类</th></tr></thead>
        <tbody>${shown.map(it => `<tr>
          <td>${escapeHtml(it.tx_time || it.tx_date)}</td>
          <td class="imp-party">${escapeHtml([it.counterparty, it.goods].filter(Boolean).join(' · ') || '—')}</td>
          <td>${it.kind === 'income' ? '收入' : '支出'}</td>
          <td class="num ${it.kind === 'income' ? 'green' : 'red'}">${it.kind === 'income' ? '+' : '-'}${money(it.amount)}</td>
          <td>${escapeHtml(it.account_label || '—')}</td>
          <td>${escapeHtml(it.category || '—')}</td>
        </tr>`).join('')}</tbody>
      </table>
    </div>
    <p class="field-hint">仅预览前 ${shown.length} 笔可导入记录${data.importable > shown.length ? `，共 ${data.importable} 笔` : ''}。</p>`;
  }
  box.innerHTML = html;
  byId('importConfirm').disabled = !data.can_import;
  byId('importConfirm').textContent = data.can_import ? `确认导入 ${data.importable} 笔` : '确认导入';
}

async function confirmImport() {
  if (!importFile || !importPreviewData || !importPreviewData.can_import || importBusy) return;
  importBusy = true;
  const btn = byId('importConfirm');
  btn.disabled = true;
  btn.textContent = '正在导入…';
  setImportStatus('正在写入账单并更新账户余额…', 'busy');
  try {
    const data = await importRequest(importFile, false);
    closeModal('importModal');
    const parts = [`成功导入 ${data.imported} 笔${data.source_label || ''}流水`];
    if (data.duplicates) parts.push(`跳过重复 ${data.duplicates} 笔`);
    if (data.skipped_neutral) parts.push(`跳过不计收支 ${data.skipped_neutral} 笔`);
    if (data.skipped_zero) parts.push(`跳过 0 元 ${data.skipped_zero} 笔`);
    toast(parts.join('，'), 'info', 4600);
    importBusy = false;
    txMeta = await api('/api/meta');
    fillTxAccounts(byId('txAccount').value);
    fillTxCategories(byId('txCategory').value);
    fillTxCategoryFilter();
    txPage = 1;
    await loadTransactions();
  } catch (err) {
    importBusy = false;
    if (err.data && 'can_import' in err.data) {
      importPreviewData = err.data;
      renderImportPreview(err.data);
    }
    setImportStatus(err.message, 'err');
    btn.disabled = !(importPreviewData && importPreviewData.can_import);
  }
}
