/* 通用图表：中性网格 + 单一语义色 */
function chart(canvasId, daily) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const w = canvas.clientWidth || 520;
  const h = 240;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  canvas.style.height = h + 'px';
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  if (!daily || !daily.length) {
    ctx.fillStyle = '#6F6862';
    ctx.font = '12px -apple-system,"Microsoft YaHei",sans-serif';
    ctx.fillText('本月暂无数据', 4, 24);
    return;
  }
  const pad = { l: 46, r: 10, t: 14, b: 26 };
  const max = Math.max(1, ...daily.flatMap(d => [Number(d.income), Number(d.expense)]));
  const plotH = h - pad.t - pad.b;
  const plotW = w - pad.l - pad.r;
  ctx.strokeStyle = '#E1D7D7';
  ctx.fillStyle = '#6F6862';
  ctx.font = '10px -apple-system,"Microsoft YaHei",sans-serif';
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + plotH * i / 4;
    ctx.beginPath();
    ctx.moveTo(pad.l, y);
    ctx.lineTo(w - pad.r, y);
    ctx.stroke();
    ctx.fillText((max * (4 - i) / 4).toFixed(0), 4, y + 3);
  }
  const step = plotW / daily.length;
  const barW = Math.max(2, Math.min(10, step * 0.26));
  daily.forEach((d, i) => {
    const x = pad.l + i * step + step * 0.2;
    const base = pad.t + plotH;
    const hi = Number(d.income) / max * plotH;
    const he = Number(d.expense) / max * plotH;
    ctx.fillStyle = '#557A57';
    ctx.fillRect(x, base - hi, barW, hi);
    ctx.fillStyle = '#A33538';
    ctx.fillRect(x + barW + 1, base - he, barW, he);
    if (daily.length <= 15 || i % Math.ceil(daily.length / 12) === 0) {
      ctx.fillStyle = '#6F6862';
      ctx.fillText(String(d.tx_date).slice(-2), x, h - 8);
    }
  });
}

/* ---------------- 财务总览 ---------------- */
async function initDashboard() {
  const monthPick = document.getElementById('monthPick');
  monthPick.value = currentMonth();
  monthPick.addEventListener('change', loadDashboard);
  await loadDashboard();
}

async function loadDashboard() {
  const month = document.getElementById('monthPick').value || currentMonth();
  const stats = await api('/api/stats?month=' + encodeURIComponent(month));
  document.getElementById('incomeTotal').textContent = money(stats.income);
  document.getElementById('expenseTotal').textContent = money(stats.expense);
  document.getElementById('monthBalance').textContent = money(stats.balance);
  document.getElementById('netAssets').textContent = money(stats.net_assets);
  chart('dailyChart', stats.daily);

  const cats = stats.categories.filter(c => c.kind === 'expense');
  const max = Math.max(1, ...cats.map(c => c.amount));
  document.getElementById('categorySummary').innerHTML = cats.length
    ? cats.map(c => `<div>
        <div class="category-row"><span class="category-label">${escapeHtml(c.category)}</span><span class="category-value">${money(c.amount)}</span></div>
        <div class="category-bar"><span style="width:${Math.max(2, c.amount / max * 100)}%"></span></div>
      </div>`).join('')
    : '<div class="subtle">本月暂无支出</div>';

  const accounts = await api('/api/accounts?month=' + encodeURIComponent(month));
  document.getElementById('accountOverview').innerHTML = accounts.slice(0, 6).map(a => {
    const credit = a.card_type === 'credit';
    return `<div class="mini-account">
      <strong>${escapeHtml(a.bank)} · ${escapeHtml(a.card_name)}</strong>
      <div class="money ${credit ? 'red' : ''}">${money(credit ? a.credit_used : a.balance)}</div>
      <small class="subtle">${credit ? '信用卡欠款' : '账户余额'}</small>
    </div>`;
  }).join('') || '<div class="subtle">尚未添加账户</div>';
  await loadBlindbox();
}

function blindboxTxn(t, when) {
  return `<div class="blindbox-line">
      <div class="blindbox-date">${escapeHtml(when)}</div>
      <div class="blindbox-main">
        <strong>${t.kind === 'income' ? '收入' : '支出'} · ${escapeHtml(t.category)}</strong>
        <span class="${t.kind === 'income' ? 'green' : 'red'}">${t.kind === 'income' ? '+' : '-'}${money(t.amount)}</span>
      </div>
      <div class="blindbox-note">${escapeHtml(t.note || '没有备注')} · ${escapeHtml(t.bank ? t.bank + ' · ' + t.card_name : (t.account || '未指定账户'))} · ${escapeHtml(t.tx_date)}</div>
    </div>`;
}

/* 历史上的今天：只翻往年同月同日，没有就是没有 */
async function loadBlindbox() {
  const body = document.getElementById('blindboxBody');
  if (!body) return;
  body.innerHTML = '<span class="subtle">正在翻账本…</span>';
  try {
    const data = await api('/api/lab/blindbox');
    if (data.found) {
      body.innerHTML = blindboxTxn(data.transaction, `${data.years_ago} 年前的今天 · ${data.source_date}`);
      return;
    }
    const [mm, dd] = String(data.month_day || '').split('-');
    const label = mm && dd ? `${Number(mm)}月${Number(dd)}日` : '今天';
    body.innerHTML = `<div class="blindbox-empty"><p class="blindbox-empty-title">往年今日（${label}）没有记录</p></div>`;
  } catch (e) {
    body.innerHTML = `<div class="subtle">${escapeHtml(e.message)}</div>`;
  }
}

/* ---------------- 转账 ---------------- */
async function initTransfers() {
  const accounts = await api('/api/accounts');
  const active = accounts.filter(a => a.active);
  const opt = active.map(a => {
    const suffix = a.card_type === 'credit' ? '（信用卡）' : (a.channel !== 'bank' ? '（电子钱包）' : '');
    return `<option value="${a.id}">${escapeHtml(a.bank + ' · ' + a.card_name)}${suffix}</option>`;
  }).join('');
  document.getElementById('fromAccount').innerHTML = '<option value="">选择转出账户</option>' + opt;
  document.getElementById('toAccount').innerHTML = '<option value="">选择转入账户</option>' + opt;
  document.getElementById('transferDate').value = dateToday();
  document.getElementById('transferForm').addEventListener('submit', async e => {
    e.preventDefault();
    try {
      await api('/api/transfers', {
        method: 'POST',
        body: JSON.stringify({
          from_account_id: document.getElementById('fromAccount').value,
          to_account_id: document.getElementById('toAccount').value,
          amount: Number(document.getElementById('transferAmount').value),
          tx_date: document.getElementById('transferDate').value,
          note: document.getElementById('transferNote').value,
        }),
      });
      document.getElementById('transferForm').reset();
      document.getElementById('transferDate').value = dateToday();
      await loadTransfers();
    } catch (err) {
      alert(err.message);
    }
  });
  await loadTransfers();
}

async function loadTransfers() {
  const list = await api('/api/transfers');
  document.getElementById('transferEmpty').classList.toggle('hidden', list.length > 0);
  document.getElementById('transferRows').innerHTML = list.map(t => `<tr>
    <td>${escapeHtml(t.tx_date)}</td>
    <td>${t.transfer_type === 'repayment' ? '信用卡还款' : '账户转账'}</td>
    <td>${escapeHtml((t.from_bank || '') + ' · ' + (t.from_name || '账户'))}</td>
    <td>${escapeHtml((t.to_bank || '') + ' · ' + (t.to_name || '账户'))}</td>
    <td class="num">${money(t.amount)}</td>
    <td>${escapeHtml(t.note || '')}</td>
    <td><div class="td-actions"><button class="icon-btn is-danger" title="删除转账" aria-label="删除转账" onclick="deleteTransfer(${t.id})">${ACT_ICON.del}</button></div></td>
  </tr>`).join('');
}

async function deleteTransfer(id) {
  if (!confirm('删除该转账记录？自动管理模式下会撤销余额联动。')) return;
  try {
    await api(`/api/transfers/${id}`, { method: 'DELETE' });
    await loadTransfers();
  } catch (e) {
    alert(e.message);
  }
}

/* ---------------- 财务统计 ---------------- */
let reportText = '';
let reportRunning = false;
let reportAbort = null;
let reportAudit = null;
let analyticsPeriod = 'month';

function analyticsPeriodValue(period = analyticsPeriod) {
  return period === 'day'
    ? (document.getElementById('analyticsDay').value || dateToday())
    : (document.getElementById('analyticsMonth').value || currentMonth());
}

function analyticsQuery(period = analyticsPeriod) {
  const params = new URLSearchParams({ period });
  if (period === 'day') params.set('day', analyticsPeriodValue('day'));
  else params.set('month', analyticsPeriodValue('month'));
  return params.toString();
}

function analyticsScope() {
  return analyticsPeriod === 'day' ? '当日' : '本月';
}

function setAnalyticsPeriod(period, reload = true) {
  analyticsPeriod = period === 'day' ? 'day' : 'month';
  try { localStorage.setItem('ledger.analytics.period', analyticsPeriod); } catch (e) {}

  document.querySelectorAll('#analyticsPeriodSwitch button[data-period]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.period === analyticsPeriod);
  });
  document.getElementById('analyticsMonthLabel').classList.toggle('hidden', analyticsPeriod !== 'month');
  document.getElementById('analyticsDayLabel').classList.toggle('hidden', analyticsPeriod !== 'day');
  if (analyticsPeriod === 'day' && !document.getElementById('analyticsDay').value) {
    document.getElementById('analyticsDay').value = dateToday();
  }
  const scope = analyticsScope();
  document.getElementById('aIncomeLabel').textContent = scope + '收入';
  document.getElementById('aExpenseLabel').textContent = scope + '支出';
  document.getElementById('analyticsCategoryTitle').textContent = scope + '收支分类';
  if (reload) loadAnalytics();
}

async function initAnalytics() {
  document.getElementById('analyticsMonth').value = currentMonth();
  document.getElementById('analyticsDay').value = dateToday();

  let saved = 'month';
  try { saved = localStorage.getItem('ledger.analytics.period') || 'month'; } catch (e) {}
  setAnalyticsPeriod(saved === 'day' ? 'day' : 'month', false);

  document.getElementById('analyticsPeriodSwitch').addEventListener('click', e => {
    const btn = e.target.closest('button[data-period]');
    if (!btn || btn.dataset.period === analyticsPeriod) return;
    resetReport();
    setAnalyticsPeriod(btn.dataset.period);
  });
  document.getElementById('analyticsMonth').addEventListener('change', () => {
    resetReport();
    resetRoast();
    loadAnalytics();
  });
  document.getElementById('analyticsDay').addEventListener('change', () => {
    resetReport();
    resetRoast();
    loadAnalytics();
  });
  document.getElementById('reportGenerate').addEventListener('click', generateReport);
  document.getElementById('reportCopy').addEventListener('click', copyReport);
  document.getElementById('reportExport').addEventListener('click', exportReport);
  document.getElementById('roastGenerate').addEventListener('click', generateRoast);
  document.getElementById('roastCopy').addEventListener('click', copyRoast);
  await loadAnalytics();
}

/* 账户资产与负债：资产 / 负债两组排行，条长 = 占本组合计的比例 */
function accountKindLabel(a) {
  if (a.card_type === 'credit') return '信用卡';
  if (a.channel === 'wechat') return '微信零钱';
  if (a.channel === 'alipay') return '支付宝余额';
  return a.debit_class ? `借记卡 · ${a.debit_class}` : '借记卡';
}

function balanceGroup(title, items, total, emptyText, zeroText, liability) {
  const rows = items.filter(i => i.amount !== 0).sort((x, y) => y.amount - x.amount);
  const zeros = items.length - rows.length;
  const head = `<div class="bs-group-head"><span>${title}</span><b class="${liability ? 'red' : ''}">${money(total)}</b></div>`;
  const body = rows.length
    ? rows.map(i => {
      const share = total > 0 ? Math.max(0, Math.min(100, i.amount / total * 100)) : 0;
      return `<div class="bs-row" title="${escapeHtml(i.name)} · ${escapeHtml(i.kind)}">
        <span class="bs-name">${escapeHtml(i.name)}</span>
        <span class="bs-kind">${escapeHtml(i.kind)}${i.off ? ' · 已停用' : ''}</span>
        <div class="bs-bar"><span style="width:${Math.max(1, share).toFixed(1)}%"></span></div>
        <span class="bs-share">${share.toFixed(1)}%</span>
        <span class="bs-amount">${money(i.amount)}</span>
      </div>`;
    }).join('')
    : `<div class="bs-empty">${emptyText}</div>`;
  const note = zeros > 0 && rows.length ? `<div class="bs-note">${zeroText.replace('N', zeros)}</div>` : '';
  return `<section class="bs-group${liability ? ' is-liability' : ''}">${head}${body}${note}</section>`;
}

function renderBalanceSheet(accounts) {
  const assets = accounts
    .filter(a => a.card_type !== 'credit')
    .map(a => ({ name: `${a.bank} · ${a.card_name}`, amount: Number(a.balance) || 0,
                 kind: accountKindLabel(a), off: !a.active }));
  const debts = accounts
    .filter(a => a.card_type === 'credit')
    .map(a => ({ name: `${a.bank} · ${a.card_name}`, amount: Number(a.credit_used) || 0,
                 kind: Number(a.credit_limit) > 0 ? `额度 ${money(a.credit_limit)}` : '信用卡',
                 off: !a.active }));

  const assetSum = assets.reduce((sum, i) => sum + i.amount, 0);
  const debtSum = debts.reduce((sum, i) => sum + i.amount, 0);
  const net = assetSum - debtSum;

  document.getElementById('bsList').innerHTML = accounts.length
    ? balanceGroup('资产 · 借记卡与钱包', assets, assetSum, '还没有借记卡或钱包账户',
                   '另有 N 个账户余额为 0', false)
      + balanceGroup('负债 · 信用卡', debts, debtSum, '没有信用卡欠款',
                     '另有 N 张卡当前无欠款', true)
    : '<div class="bs-empty">尚未添加账户</div>';

  const netEl = document.getElementById('bsNet');
  netEl.textContent = money(net);
  netEl.classList.toggle('red', net < 0);
  document.getElementById('bsRatio').textContent =
    assetSum > 0 ? `负债率 ${(debtSum / assetSum * 100).toFixed(1)}%` : '';
}

async function loadAnalytics() {
  const query = analyticsQuery();
  const stats = await api('/api/stats?' + query);
  const month = stats.month || currentMonth();
  const accounts = await api('/api/accounts?month=' + encodeURIComponent(month));

  document.getElementById('aIncome').textContent = money(stats.income);
  document.getElementById('aExpense').textContent = money(stats.expense);
  document.getElementById('aAssets').textContent = money(stats.assets);
  document.getElementById('aLiabilities').textContent = money(stats.liabilities);

  const groups = stats.categories;
  const maxCat = Math.max(1, ...groups.map(c => Number(c.amount)));
  document.getElementById('analyticsCategories').innerHTML = groups.length
    ? groups.map(c => `<div>
        <div class="category-row">
          <span class="category-label">${c.kind === 'income' ? '收入' : '支出'} · ${escapeHtml(c.category)}</span>
          <span class="category-value ${c.kind === 'income' ? 'green' : ''}">${money(c.amount)}</span>
        </div>
        <div class="category-bar ${c.kind === 'income' ? 'income' : ''}"><span style="width:${Math.max(2, c.amount / maxCat * 100)}%"></span></div>
      </div>`).join('')
    : `<div class="subtle">${analyticsScope()}暂无记录</div>`;

  renderBalanceSheet(accounts);

  document.getElementById('analyticsLimits').innerHTML = stats.limit_cards.length
    ? stats.limit_cards.map(c => `<div>
        <div class="category-row">
          <span class="category-label">${escapeHtml(c.name)}${analyticsPeriod === 'day' ? ` <small class="subtle">· 当日消费 ${money(c.day_used || 0)}</small>` : ''}</span>
          <span class="category-value">${money(c.used)} / ${money(c.limit)}${c.over ? ' · 已超限' : ''}</span>
        </div>
        <div class="category-bar ${c.over ? 'over' : ''}"><span style="width:${Math.min(100, c.percent || 0)}%"></span></div>
      </div>`).join('')
    : '<div class="subtle">尚未设置月限额。可在银行卡管理中为账户填写“每月最高使用额度”。</div>';
}

function setReportStatus(text, withSpinner, isError) {
  const host = document.getElementById('reportStatus');
  if (!text) {
    host.classList.add('hidden');
    host.classList.remove('is-error');
    host.innerHTML = '';
    return;
  }
  host.classList.remove('hidden');
  host.classList.toggle('is-error', !!isError);
  host.innerHTML = (withSpinner ? '<span class="spinner"></span>' : '') + `<span>${escapeHtml(text)}</span>`;
}

function resetReport() {
  if (reportAbort) {
    reportAbort.abort();
    reportAbort = null;
  }
  reportRunning = false;
  reportText = '';
  reportAudit = null;
  document.getElementById('reportBody').innerHTML = '';
  document.getElementById('reportCopy').classList.add('hidden');
  document.getElementById('reportExport').classList.add('hidden');
  document.getElementById('reportError').classList.add('hidden');
  document.getElementById('reportError').textContent = '';
  setReportStatus('');
  const btn = document.getElementById('reportGenerate');
  btn.disabled = false;
  btn.textContent = '生成财务报告';
}

async function generateReport() {
  if (reportRunning) return;
  const period = analyticsPeriod;
  const value = analyticsPeriodValue(period);
  resetReport();
  reportRunning = true;
  const btn = document.getElementById('reportGenerate');
  btn.disabled = true;
  btn.textContent = '生成中…';
  document.getElementById('reportBody').innerHTML = '';
  setReportStatus(`正在分析 ${value} 账本…`, true);
  reportAbort = new AbortController();
  try {
    const res = await fetch('/api/report', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(period === 'day' ? { period, day: value } : { period, month: value }),
      signal: reportAbort.signal,
    });
    if (!res.ok) {
      if (res.status === 401) {
        location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search);
        return;
      }
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || `生成失败（${res.status}）`);
    }
    if (!res.body) throw new Error('当前浏览器不支持流式响应');
    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index;
      while ((index = buffer.indexOf('\n\n')) >= 0) {
        handleReportChunk(buffer.slice(0, index));
        buffer = buffer.slice(index + 2);
      }
    }
  } catch (err) {
    if (err.name !== 'AbortError') showReportError(err.message);
  } finally {
    reportRunning = false;
    reportAbort = null;
    btn.disabled = false;
    btn.textContent = reportText ? '重新生成' : '生成财务报告';
  }
}

function handleReportChunk(chunk) {
  let event = 'message';
  let data = '';
  chunk.split('\n').forEach(line => {
    if (line.startsWith('event:')) event = line.slice(6).trim();
    else if (line.startsWith('data:')) data += line.slice(5).trim();
  });
  if (!data) return;
  let payload;
  try {
    payload = JSON.parse(data);
  } catch (e) {
    return;
  }
  if (event === 'start') {
  } else if (event === 'delta') {
    reportText += payload.text || '';
    renderReport();
  } else if (event === 'audit') {
    const n = (payload.issues || []).length;
    setReportStatus(`发现 ${n} 处与账本不一致的地方，正在按账本重写…`, true);
  } else if (event === 'replace') {
    reportText = payload.text || '';
    reportAudit = { reason: payload.reason || '', issues: payload.issues || [] };
    renderReport();
    if (payload.reason === 'fallback') {
      document.getElementById('reportError').classList.add('hidden');
      setReportStatus('模型输出与账本冲突，已改为按账本数据生成的确定性摘要', false, true);
    } else {
      setReportStatus('已按账本数据重写', false);
    }
  } else if (event === 'error') {
    showReportError(payload.error || '生成失败');
  } else if (event === 'done') {
    if (payload && payload.audit) reportAudit = Object.assign({}, reportAudit, payload.audit);
    finishReport();
  }
}

function renderReport() {
  const host = document.getElementById('reportBody');
  host.innerHTML = renderReportHtml(reportText);
  host.scrollTop = host.scrollHeight;
  document.getElementById('reportCopy').classList.toggle('hidden', !reportText.trim());
  document.getElementById('reportExport').classList.toggle('hidden', !reportText.trim());
}

function renderReportHtml(text) {
  const lines = escapeHtml(text).split('\n');
  const out = [];
  let inList = false;
  const closeList = () => {
    if (inList) {
      out.push('</ul>');
      inList = false;
    }
  };
  const inline = s => s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>').replace(/`([^`]+)`/g, '<code>$1</code>');
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      closeList();
      continue;
    }
    let m;
    if ((m = line.match(/^#{1,4}\s+(.+)$/)) || (m = line.match(/^【(.+)】$/)) ||
        (m = line.match(/^\*\*(.+)\*\*$/)) || (m = line.match(/^[一二三四五六七八九十]+、\s*(.+)$/))) {
      closeList();
      out.push(`<h4>${inline(m[1])}</h4>`);
      continue;
    }
    if ((m = line.match(/^[-*•]\s+(.+)$/)) || (m = line.match(/^\d+[.、]\s*(.+)$/))) {
      if (!inList) {
        out.push('<ul>');
        inList = true;
      }
      out.push(`<li>${inline(m[1])}</li>`);
      continue;
    }
    closeList();
    out.push(`<p>${inline(line)}</p>`);
  }
  closeList();
  return out.join('');
}

function finishReport() {
  if (!reportText.trim()) {
    showReportError('模型没有返回内容，请到设置页检查模型配置。');
    return;
  }
  setReportStatus('');
  renderReport();
}

function showReportError(message) {
  reportRunning = false;
  setReportStatus('');
  const box = document.getElementById('reportError');
  box.textContent = message;
  box.classList.remove('hidden');
  const btn = document.getElementById('reportGenerate');
  btn.disabled = false;
  btn.textContent = reportText ? '重新生成' : '生成财务报告';
}

async function copyReport() {
  if (!reportText.trim()) return;
  try {
    await navigator.clipboard.writeText(reportText);
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = reportText;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
  }
  toast('报告已复制');
}

function exportReport() {
  if (!reportText.trim()) return;
  const label = analyticsPeriodValue();
  const blob = new Blob([reportText], { type: 'text/markdown;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `财务报告_${label}.md`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/* ---------------- AI 毒舌管家 ---------------- */
let roastText = '';
let roastRunning = false;
let roastAbort = null;
let roastAudit = null;

function roastMonth() {
  const value = analyticsPeriodValue();
  return analyticsPeriod === 'day' ? value.slice(0, 7) : value;
}

function resetRoast() {
  if (roastAbort) {
    roastAbort.abort();
    roastAbort = null;
  }
  roastRunning = false;
  roastText = '';
  roastAudit = null;
  document.getElementById('roastBody').innerHTML = '';
  document.getElementById('roastCopy').classList.add('hidden');
  document.getElementById('roastError').classList.add('hidden');
  document.getElementById('roastError').textContent = '';
  const status = document.getElementById('roastStatus');
  status.classList.add('hidden');
  status.innerHTML = '';
  const btn = document.getElementById('roastGenerate');
  btn.disabled = false;
  btn.textContent = '让管家吐槽一下';
}

async function generateRoast() {
  if (roastRunning) return;
  const month = roastMonth();
  resetRoast();
  roastRunning = true;
  const btn = document.getElementById('roastGenerate');
  btn.disabled = true;
  btn.textContent = '管家思考中…';
  document.getElementById('roastBody').innerHTML = '';
  const status = document.getElementById('roastStatus');
  status.classList.remove('hidden');
  status.innerHTML = '<span class="spinner"></span><span>管家正在翻你的账本…</span>';
  roastAbort = new AbortController();
  try {
    const res = await fetch('/api/roast', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ month }),
      signal: roastAbort.signal,
    });
    if (res.status === 401) {
      location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search);
      return;
    }
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || `生成失败（${res.status}）`);
    }
    if (!res.body) throw new Error('当前浏览器不支持流式响应');
    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index;
      while ((index = buffer.indexOf('\n\n')) >= 0) {
        handleRoastChunk(buffer.slice(0, index));
        buffer = buffer.slice(index + 2);
      }
    }
  } catch (err) {
    if (err.name !== 'AbortError') showRoastError(err.message);
  } finally {
    roastRunning = false;
    roastAbort = null;
    btn.disabled = false;
    btn.textContent = roastText ? '再吐槽一次' : '让管家吐槽一下';
  }
}

function handleRoastChunk(chunk) {
  let event = 'message';
  let data = '';
  chunk.split('\n').forEach(line => {
    if (line.startsWith('event:')) event = line.slice(6).trim();
    else if (line.startsWith('data:')) data += line.slice(5).trim();
  });
  if (!data) return;
  let payload;
  try { payload = JSON.parse(data); } catch (e) { return; }
  if (event === 'start') {
  } else if (event === 'delta') {
    roastText += payload.text || '';
    document.getElementById('roastBody').innerHTML = renderReportHtml(roastText);
    document.getElementById('roastBody').scrollTop = document.getElementById('roastBody').scrollHeight;
    document.getElementById('roastCopy').classList.toggle('hidden', !roastText.trim());
  } else if (event === 'audit') {
    const status = document.getElementById('roastStatus');
    status.classList.remove('hidden');
    status.innerHTML = '<span class="spinner"></span><span>发现与账本不一致的地方，管家正在重写…</span>';
  } else if (event === 'replace') {
    roastText = payload.text || '';
    roastAudit = { reason: payload.reason || '', issues: payload.issues || [] };
    document.getElementById('roastBody').innerHTML = renderReportHtml(roastText);
    document.getElementById('roastCopy').classList.toggle('hidden', !roastText.trim());
    if (payload.reason === 'fallback') {
      document.getElementById('roastStatus').classList.add('hidden');
    }
  } else if (event === 'error') {
    showRoastError(payload.error || '生成失败');
  } else if (event === 'done') {
    if (payload && payload.audit) roastAudit = Object.assign({}, roastAudit, payload.audit);
    finishRoast();
  }
}

function finishRoast() {
  if (!roastText.trim()) {
    showRoastError('模型没有返回内容，请到设置页检查模型配置。');
    return;
  }
  document.getElementById('roastStatus').classList.add('hidden');
  document.getElementById('roastCopy').classList.remove('hidden');
}

function showRoastError(message) {
  roastRunning = false;
  const status = document.getElementById('roastStatus');
  status.classList.add('hidden');
  status.innerHTML = '';
  const box = document.getElementById('roastError');
  box.textContent = message;
  box.classList.remove('hidden');
  const btn = document.getElementById('roastGenerate');
  btn.disabled = false;
  btn.textContent = roastText ? '再吐槽一次' : '让管家吐槽一下';
}

async function copyRoast() {
  if (!roastText.trim()) return;
  try {
    await navigator.clipboard.writeText(roastText);
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = roastText;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
  }
  toast('吐槽已复制');
}
