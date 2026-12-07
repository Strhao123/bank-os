let txList = [];
let txMeta = { expense_categories: [], income_categories: [], accounts: [] };
let txPeriod = 'month';

const byId = id => document.getElementById(id);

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

async function initTransactions() {
  txMeta = await api('/api/meta');
  byId('txMonth').value = currentMonth();
  byId('txDay').value = dateToday();
  byId('txDate').value = dateToday();

  let saved = 'month';
  try { saved = localStorage.getItem('ledger.transactions.period') || 'month'; } catch (e) {}
  setTxPeriod(saved === 'day' ? 'day' : 'month', false);

  byId('txPeriodSwitch').addEventListener('click', e => {
    const btn = e.target.closest('button[data-period]');
    if (btn) setTxPeriod(btn.dataset.period);
  });
  byId('txMonth').addEventListener('change', loadTransactions);
  byId('txDay').addEventListener('change', loadTransactions);
  byId('txKind').addEventListener('change', loadTransactions);
  byId('txSearch').addEventListener('input', loadTransactions);
  byId('txType').addEventListener('change', fillTxCategories);
  byId('txForm').addEventListener('submit', saveTx);

  fillTxAccounts();
  fillTxCategories();
  await loadTransactions();
}

function setTxPeriod(period, reload = true) {
  txPeriod = period === 'day' ? 'day' : 'month';
  try { localStorage.setItem('ledger.transactions.period', txPeriod); } catch (e) {}

  document.querySelectorAll('#txPeriodSwitch button[data-period]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.period === txPeriod);
  });
  byId('txMonth').classList.toggle('hidden', txPeriod !== 'month');
  byId('txDay').classList.toggle('hidden', txPeriod !== 'day');
  if (txPeriod === 'day' && !byId('txDay').value) byId('txDay').value = dateToday();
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
    txList = await api('/api/transactions?' + params.toString());

    const exportParams = new URLSearchParams();
    if (txPeriod === 'day') exportParams.set('day', txPeriodValue('day'));
    else exportParams.set('month', txPeriodValue('month'));
    if (byId('txKind').value) exportParams.set('kind', byId('txKind').value);
    byId('txExport').href = '/api/export?' + exportParams.toString();

    renderTransactions();
  } catch (e) {
    alert(e.message);
  }
}

function renderTransactions() {
  const body = byId('txRows');
  byId('txEmpty').classList.toggle('hidden', txList.length > 0);
  byId('txEmpty').textContent = txPeriod === 'day' ? '当日没有账单记录' : '本月没有账单记录';

  body.innerHTML = txList.map(t => `<tr>
    <td>${escapeHtml(t.tx_date)}</td>
    <td>${t.kind === 'income' ? '收入' : '支出'}</td>
    <td>${escapeHtml(t.category)}</td>
    <td class="${t.kind === 'income' ? 'green' : 'red'}">${t.kind === 'income' ? '+' : '-'}${money(t.amount)}</td>
    <td>${escapeHtml(t.bank ? t.bank + ' · ' + t.card_name : (t.account || '—'))}</td>
    <td>${escapeHtml(t.note || '')}</td>
    <td><button class="btn btn-secondary" onclick="editTx(${t.id})">编辑</button> <button class="btn btn-danger" onclick="deleteTx(${t.id})">删除</button></td>
  </tr>`).join('');

  const income = txList.reduce((sum, t) => sum + (t.kind === 'income' ? Number(t.amount) : 0), 0);
  const expense = txList.reduce((sum, t) => sum + (t.kind === 'expense' ? Number(t.amount) : 0), 0);
  byId('txSummary').textContent =
    `${txPeriod === 'day' ? '当日' : '本月'} · ${txList.length} 笔 · 收入 ${money(income)} · 支出 ${money(expense)} · 结余 ${money(income - expense)}`;
}

function openTxForm(t = null) {
  byId('txForm').reset();
  byId('txId').value = t?.id || '';
  byId('txModalTitle').textContent = t ? '编辑账单' : '新增账单';
  byId('txType').value = t?.kind || 'expense';
  byId('txAmount').value = t?.amount || '';
  byId('txDate').value = t?.tx_date || (txPeriod === 'day' ? txPeriodValue('day') : dateToday());
  byId('txNote').value = t?.note || '';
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
