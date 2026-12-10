let txList = [];
let txMeta = { expense_categories: [], income_categories: [], accounts: [], moods: [] };
let txPeriod = 'month';
let txPage = 1;
let txPageSize = 20;
let txPages = 0;
let txTotal = 0;
let txSearchTimer = null;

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
  const search = byId('txSearch').value.trim();
  if (search) params.set('search', search);
  return params;
}

/* 筛选条件写进 URL：刷新、分享、前进后退都能恢复同一个视图 */
function txSyncUrl() {
  const params = new URLSearchParams();
  params.set('period', txPeriod);
  if (txPeriod === 'day') params.set('day', txPeriodValue('day'));
  else params.set('month', txPeriodValue('month'));
  if (byId('txKind').value) params.set('kind', byId('txKind').value);
  if (byId('txSearch').value.trim()) params.set('search', byId('txSearch').value.trim());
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
  if (params.get('search')) byId('txSearch').value = params.get('search');
  const size = Number(params.get('page_size'));
  if ([10, 20, 50, 100].includes(size)) txPageSize = size;
  const page = Number(params.get('page'));
  if (page > 0) txPage = page;
}

async function initTransactions() {
  txMeta = await api('/api/meta');
  byId('txMonth').value = currentMonth();
  byId('txDay').value = dateToday();
  byId('txDate').value = dateToday();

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
  byId('txType').addEventListener('change', fillTxCategories);
  byId('txForm').addEventListener('submit', saveTx);
  byId('txMoodChips').addEventListener('click', e => {
    const chip = e.target.closest('.mood-chip');
    if (!chip) return;
    setTxMood(byId('txMood').value === chip.dataset.mood ? '' : chip.dataset.mood);
  });

  fillTxAccounts();
  fillTxCategories();
  fillTxMoods();
  syncTxPeriodUi();
  await loadTransactions();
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

function fillTxCategories() {
  const cats = byId('txType').value === 'income' ? txMeta.income_categories : txMeta.expense_categories;
  byId('txCategory').innerHTML = cats.map(c => `<option>${escapeHtml(c)}</option>`).join('');
}

function fillTxAccounts() {
  byId('txAccount').innerHTML = '<option value="">不关联账户</option>' + txMeta.accounts.map(a =>
    `<option value="${a.id}">${escapeHtml(a.bank + ' · ' + a.card_name)}${a.card_type === 'credit' ? '（信用卡）' : ''}</option>`
  ).join('');
}

async function loadTransactions() {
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

function renderTransactions(data) {
  const body = byId('txRows');
  const empty = byId('txEmpty');
  empty.classList.toggle('hidden', txTotal > 0);
  const filtered = !!(byId('txKind').value || byId('txSearch').value.trim());
  empty.textContent = filtered
    ? '没有符合当前筛选条件的账单，试试放宽条件'
    : (txPeriod === 'day' ? '当日没有账单记录' : '本月没有账单记录');

  body.innerHTML = txList.map(t => {
    const mood = (txMeta.moods || []).find(m => m.key === t.mood);
    const moodHtml = mood ? `<span class="tx-mood" title="${escapeHtml(mood.label)}">${mood.emoji}</span>` : '';
    const impulseHtml = t.impulse ? '<span class="tx-impulse" title="冲动消费">冲动</span>' : '';
    return `<tr>
    <td>${escapeHtml(t.tx_date)}</td>
    <td>${t.kind === 'income' ? '收入' : '支出'}</td>
    <td>${moodHtml}${escapeHtml(t.category)}${impulseHtml}</td>
    <td class="${t.kind === 'income' ? 'green' : 'red'}">${t.kind === 'income' ? '+' : '-'}${money(t.amount)}</td>
    <td>${escapeHtml(t.bank ? t.bank + ' · ' + t.card_name : (t.account || '—'))}</td>
    <td>${escapeHtml(t.note || '')}</td>
    <td class="tx-time" title="创建于本地时间">${escapeHtml(t.created_at_local || '—')}</td>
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
}

function openTxForm(t = null) {
  byId('txForm').reset();
  byId('txId').value = t?.id || '';
  byId('txModalTitle').textContent = t ? '编辑账单' : '新增账单';
  byId('txType').value = t?.kind || 'expense';
  byId('txAmount').value = t?.amount || '';
  byId('txDate').value = t?.tx_date || (txPeriod === 'day' ? txPeriodValue('day') : dateToday());
  byId('txNote').value = t?.note || '';
  setTxMood(t?.mood || '');
  byId('txImpulse').checked = !!t?.impulse;
  fillTxCategories();
  byId('txCategory').value = t?.category || byId('txCategory').options[0]?.value;
  byId('txAccount').value = t?.account_id || '';
  openModal('txModal');
}

function editTx(id) {
  openTxForm(txList.find(t => t.id === id));
}

async function saveTx(e) {
  e.preventDefault();
  const id = byId('txId').value;
  const d = {
    kind: byId('txType').value,
    amount: Number(byId('txAmount').value),
    category: byId('txCategory').value,
    account_id: byId('txAccount').value || null,
    tx_date: byId('txDate').value,
    note: byId('txNote').value,
    mood: byId('txMood').value || '',
    impulse: byId('txImpulse').checked ? 1 : 0,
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
