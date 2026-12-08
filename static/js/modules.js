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
    ctx.fillStyle = '#8b9099';
    ctx.font = '12px -apple-system,"Microsoft YaHei",sans-serif';
    ctx.fillText('本月暂无数据', 4, 24);
    return;
  }
  const pad = { l: 46, r: 10, t: 14, b: 26 };
  const max = Math.max(1, ...daily.flatMap(d => [Number(d.income), Number(d.expense)]));
  const plotH = h - pad.t - pad.b;
  const plotW = w - pad.l - pad.r;
  ctx.strokeStyle = '#e8eaed';
  ctx.fillStyle = '#8b9099';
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
    ctx.fillStyle = '#1a7a52';
    ctx.fillRect(x, base - hi, barW, hi);
    ctx.fillStyle = '#a83c3c';
    ctx.fillRect(x + barW + 1, base - he, barW, he);
    if (daily.length <= 15 || i % Math.ceil(daily.length / 12) === 0) {
      ctx.fillStyle = '#8b9099';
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

async function loadBlindbox() {
  const body = document.getElementById('blindboxBody');
  if (!body) return;
  try {
    const data = await api('/api/lab/blindbox');
    if (!data.found) {
      body.innerHTML = '<div class="subtle">账本还太新，等有几天旧账单后就能翻到“历史上的今天”。</div>';
      return;
    }
    const t = data.transaction;
    const when = data.reason === 'same_day' && data.years_ago > 0
      ? `${data.years_ago} 年前的今天`
      : `${data.days_ago} 天前`;
    body.innerHTML = `<div class="blindbox-line">
      <div class="blindbox-date">${escapeHtml(when)}</div>
      <div class="blindbox-main">
        <strong>${t.kind === 'income' ? '收入' : '支出'} · ${escapeHtml(t.category)}</strong>
        <span class="${t.kind === 'income' ? 'green' : 'red'}">${t.kind === 'income' ? '+' : '-'}${money(t.amount)}</span>
      </div>
      <div class="blindbox-note">${escapeHtml(t.note || '没有备注')} · ${escapeHtml(t.bank ? t.bank + ' · ' + t.card_name : (t.account || '未指定账户'))} · ${escapeHtml(t.tx_date)}</div>
    </div>`;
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
    <td><button class="btn btn-danger" onclick="deleteTransfer(${t.id})">删除</button></td>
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
let reportModel = '';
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
  const model = document.getElementById('reportModel');
  if (model) {
    model.textContent =
      `由本地 Ollama 模型基于${analyticsPeriod === 'day' ? '所选日期' : '当前月份'}的账本数据生成`;
  }
  // 占位段落会随重置/生成被整体替换，这里只在仍存在时同步文案
  const placeholder = document.getElementById('reportPlaceholder');
  if (placeholder) placeholder.innerHTML = reportPlaceholderHtml();
  if (reload) loadAnalytics();
}

function reportPlaceholderHtml() {
  const scope = analyticsScope();
  return `点击“生成财务报告”，系统会汇总${scope}收支、分类明细、账户余额与额度使用情况，调用本地 Ollama 生成分析报告。使用前请确认 <code>ollama serve</code> 已运行，并已下载模型（默认 <code>qwen2.5:3b</code>）。`;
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
  checkOllama();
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
  document.getElementById('analyticsLimitHint').textContent =
    analyticsPeriod === 'day'
      ? '月限额按自然月统计 · 当日消费单独列出 · 仅显示已设置月限额的账户'
      : '月限额按自然月统计 · 仅显示已设置月限额的账户';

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

  document.getElementById('analyticsAccounts').innerHTML = accounts.map(a => {
    const credit = a.card_type === 'credit';
    const kind = credit ? '信用卡' : (a.channel === 'wechat' ? '微信' : a.channel === 'alipay' ? '支付宝' : '借记卡');
    return `<div class="category-row">
      <span class="category-label">${escapeHtml(a.bank + ' · ' + a.card_name)}（${kind}）</span>
      <span class="category-value ${credit ? 'red' : ''}">${money(credit ? a.credit_used : a.balance)}</span>
    </div>`;
  }).join('') || '<div class="subtle">尚未添加账户</div>';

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

async function checkOllama() {
  const note = document.getElementById('reportNote');
  try {
    const status = await api('/api/ollama/status');
    reportModel = status.model || '';
    if (status.ok) {
      document.getElementById('reportModel').textContent =
        `本地模型 ${status.model}${status.model_ready ? '' : '（未检测到该模型，请先 ollama pull）'}`;
      note.textContent = `服务地址 ${status.base_url} · 报告在本机生成，账本数据不会上传。`;
    } else {
      document.getElementById('reportModel').textContent = '本地 Ollama 未连接';
      note.textContent = `未检测到 Ollama（${status.base_url}）。请先运行 ollama serve，并可通过 OLLAMA_BASE_URL、OLLAMA_MODEL 调整地址与模型。`;
    }
  } catch (e) {
    note.textContent = '无法获取 Ollama 状态，生成时会再次尝试连接。';
  }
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
  const body = document.getElementById('reportBody');
  body.innerHTML = `<p class="report-placeholder" id="reportPlaceholder">${reportPlaceholderHtml()}</p>`;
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
  setReportStatus(`正在分析 ${value} 账本并等待本地模型输出…`, true);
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
    reportModel = payload.model || reportModel;
    if (payload.model) {
      document.getElementById('reportModel').textContent = `本地模型 ${payload.model} · 正在生成`;
    }
  } else if (event === 'delta') {
    reportText += payload.text || '';
    renderReport();
  } else if (event === 'error') {
    showReportError(payload.error || '生成失败');
  } else if (event === 'done') {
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
    showReportError('模型没有返回内容。请确认模型已下载（ollama pull ' + (reportModel || 'qwen2.5:3b') + '）。');
    return;
  }
  setReportStatus('');
  document.getElementById('reportModel').textContent =
    `本地模型 ${reportModel || 'Ollama'} · ${analyticsPeriodValue()}`;
  document.getElementById('reportNote').textContent = '报告在本机生成，账本数据未上传；内容仅供参考。';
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
  const note = document.getElementById('reportNote');
  const original = note.textContent;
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
  note.textContent = '报告已复制到剪贴板';
  setTimeout(() => { note.textContent = original; }, 2000);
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

function roastMonth() {
  const value = analyticsPeriodValue();
  return analyticsPeriod === 'day' ? value.slice(0, 7) : value;
}

function roastPlaceholder() {
  return '点一下“让管家吐槽一下”，它会结合本月收支、分类、冲动消费、心情和冷静室数据，写一段 250–400 字的月度吐槽。纯属娱乐，不构成财务建议。';
}

function resetRoast() {
  if (roastAbort) {
    roastAbort.abort();
    roastAbort = null;
  }
  roastRunning = false;
  roastText = '';
  document.getElementById('roastBody').innerHTML = `<p class="report-placeholder">${roastPlaceholder()}</p>`;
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
    document.getElementById('roastModel').textContent = `本地模型 ${payload.model || 'Ollama'} · 正在吐槽`;
  } else if (event === 'delta') {
    roastText += payload.text || '';
    document.getElementById('roastBody').innerHTML = renderReportHtml(roastText);
    document.getElementById('roastBody').scrollTop = document.getElementById('roastBody').scrollHeight;
    document.getElementById('roastCopy').classList.toggle('hidden', !roastText.trim());
  } else if (event === 'error') {
    showRoastError(payload.error || '生成失败');
  } else if (event === 'done') {
    finishRoast();
  }
}

function finishRoast() {
  if (!roastText.trim()) {
    showRoastError('模型没有返回内容。请确认 Ollama 已启动并已下载模型。');
    return;
  }
  document.getElementById('roastStatus').classList.add('hidden');
  document.getElementById('roastModel').textContent = '管家点评 · 仅供娱乐';
  document.getElementById('roastNote').textContent = '由本地 Ollama 生成，账本数据未上传；内容仅供娱乐。';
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
  const note = document.getElementById('roastNote');
  const original = note.textContent;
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
  note.textContent = '吐槽已复制到剪贴板';
  setTimeout(() => { note.textContent = original; }, 2000);
}
