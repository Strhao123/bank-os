/* ============================================================
   银行卡管理 —— 交互逻辑
   视图切换 / 机构折叠 / 搜索 / 卡片操作收纳 / 封面完整预览
   ============================================================ */

let accountCache = [];
let accountCategoryCache = [];
let activeAccountFilter = 'all';
let searchQuery = '';
let viewMode = 'grid';
let groupMode = true;
let collapsedGroups = new Set();
let coverOriginal = '';
let coverRemoved = false;
let confirmResolver = null;
let previewObjectUrl = '';
let sortMode = false;
let sortPrevView = null;
let pinnedId = null;
let groupOrder = [];

const CHANNEL_LABEL = { bank: '银行卡', wechat: '微信', alipay: '支付宝' };
const COVER_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];
const COVER_MAX = 5 * 1024 * 1024;
const LS_VIEW = 'ledger.accounts.view';
const LS_GROUP = 'ledger.accounts.group';
const LS_COLLAPSED = 'ledger.accounts.collapsed';

/* 卡面配色：按机构取一组沉稳的深色渐变，不用高饱和撞色 */
const BANKS = {
  '工商银行': { g1: '#B01B2E', g2: '#5A0F19', mark: '工' },
  '农业银行': { g1: '#1C7A5E', g2: '#0A3025', mark: '农' },
  '建设银行': { g1: '#12459B', g2: '#082648', mark: '建' },
  '中国银行': { g1: '#A81421', g2: '#45070E', mark: '中' },
  '交通银行': { g1: '#123E7C', g2: '#061D3C', mark: '交' },
  '招商银行': { g1: '#BE1418', g2: '#5E0A0C', mark: '招' },
  '广发银行': { g1: '#9A1B22', g2: '#45080B', mark: '广' },
  '浦发银行': { g1: '#1B4C8C', g2: '#0A2143', mark: '浦' },
  '中信银行': { g1: '#B31B1B', g2: '#470808', mark: '信' },
  '邮储银行': { g1: '#0B7A3E', g2: '#03301A', mark: '邮' },
  '民生银行': { g1: '#0F5FA8', g2: '#062B4E', mark: '民' },
  '兴业银行': { g1: '#123E7C', g2: '#061D3C', mark: '兴' },
  '微信': { g1: '#17A45C', g2: '#064D2C', mark: '微' },
  '支付宝': { g1: '#1E6FE0', g2: '#0A3577', mark: '支' },
  default: { g1: '#3A4556', g2: '#141A24', mark: '卡' }
};

function bankMeta(a) {
  if (a.channel === 'wechat') return BANKS['微信'];
  if (a.channel === 'alipay') return BANKS['支付宝'];
  const name = (a.bank || '').trim();
  if (name && BANKS[name]) return BANKS[name];
  for (const key of Object.keys(BANKS)) {
    if (key === 'default') continue;
    const short = key.replace('银行', '');
    if (short && name.includes(short)) return BANKS[key];
  }
  return BANKS.default;
}

/* ---------- 初始化 ---------- */

async function initAccounts() {
  try {
    const savedView = localStorage.getItem(LS_VIEW);
    if (savedView === 'list' || savedView === 'grid') viewMode = savedView;
    const savedGroup = localStorage.getItem(LS_GROUP);
    if (savedGroup === '0') groupMode = false;
    const savedCollapsed = JSON.parse(localStorage.getItem(LS_COLLAPSED) || '[]');
    if (Array.isArray(savedCollapsed)) collapsedGroups = new Set(savedCollapsed);
  } catch (e) { /* 忽略存储异常 */ }

  document.getElementById('accountFilters').addEventListener('click', e => {
    const btn = e.target.closest('[data-filter]');
    if (!btn) return;
    activeAccountFilter = btn.dataset.filter;
    document.querySelectorAll('#accountFilters .acc-chip')
      .forEach(x => x.classList.toggle('active', x === btn));
    renderAccounts();
  });

  document.getElementById('accountSearch').addEventListener('input', e => {
    searchQuery = e.target.value.trim().toLowerCase();
    renderAccounts();
  });

  document.getElementById('accountViewSwitch').addEventListener('click', e => {
    const btn = e.target.closest('[data-view]');
    if (!btn) return;
    if (sortMode) setSort(false);          // 切换视图先结束排序，避免拖拽句柄与行布局混在一起
    viewMode = btn.dataset.view;
    try { localStorage.setItem(LS_VIEW, viewMode); } catch (err) {}
    syncViewButtons();
    renderAccounts();
  });

  document.getElementById('foldAllBtn').addEventListener('click', toggleAllGroups);
  document.getElementById('groupToggle').addEventListener('click', () => {
    if (sortMode) setSort(false);
    groupMode = !groupMode;
    try { localStorage.setItem(LS_GROUP, groupMode ? '1' : '0'); } catch (err) {}
    syncGroupToggle();
    renderAccounts();
  });
  document.getElementById('accountForm').addEventListener('submit', saveAccount);
  document.getElementById('adjustForm').addEventListener('submit', saveAdjustment);
  document.getElementById('cardType').addEventListener('change', applyChannelUI);
  document.getElementById('accountSortToggle').addEventListener('click', () => setSort(!sortMode));
  bindReorder();
  document.getElementById('accountChannel').addEventListener('change', () => {
    const channel = document.getElementById('accountChannel').value;
    const bank = document.getElementById('bankName');
    if (channel !== 'bank' && !document.getElementById('accountId').value) {
      bank.value = CHANNEL_LABEL[channel];
    }
    applyChannelUI();
  });
  document.getElementById('coverFile').addEventListener('change', onCoverPicked);

  // 点击空白处收起“更多”菜单与图片预览
  document.addEventListener('click', e => {
    if (!e.target.closest('.acc-more')) closeAllMenus();
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      closeAllMenus();
      closeLightbox();
      if (sortMode && !dragState.el) setSort(false);
    }
  });

  document.getElementById('confirmCancel').addEventListener('click', () => resolveConfirm(false));
  document.getElementById('confirmOk').addEventListener('click', () => resolveConfirm(true));
  document.getElementById('confirmBackdrop').addEventListener('click', e => {
    if (e.target.id === 'confirmBackdrop') resolveConfirm(false);
  });

  syncViewButtons();
  syncGroupToggle();
  await refreshAccountCategories();
  await refreshAccounts();
}

/* 账户表单的分类下拉：新建/编辑账户时必须选一个关联分类 */
async function refreshAccountCategories() {
  const data = await api('/api/categories').catch(() => ({ items: [] }));
  accountCategoryCache = data.items || [];
  const sel = document.getElementById('accountCategory');
  if (!sel) return;
  const current = sel.value;
  sel.innerHTML = '<option value="">请选择关联分类</option>' + accountCategoryCache.map(c =>
    `<option value="${c.id}">${escapeHtml(c.name)}</option>`).join('');
  if (current && accountCategoryCache.some(c => String(c.id) === String(current))) sel.value = current;
}

function syncGroupToggle() {
  const btn = document.getElementById('groupToggle');
  btn.classList.toggle('on', groupMode);
  btn.textContent = groupMode ? '按机构分组' : '平铺显示';
  btn.setAttribute('aria-pressed', groupMode ? 'true' : 'false');
}

function syncViewButtons() {
  document.querySelectorAll('#accountViewSwitch [data-view]')
    .forEach(b => b.classList.toggle('on', b.dataset.view === viewMode));
}

/* ---------- 数据 ---------- */

async function refreshAccounts() {
  // 机构顺序与账户列表一起取，缺任何一份都不影响页面可用
  const [rows, order] = await Promise.all([
    api('/api/accounts'),
    api('/api/group-order').catch(() => ({ order: [] }))
  ]);
  accountCache = rows;
  groupOrder = Array.isArray(order && order.order) ? order.order : [];
  renderAccounts();
}

/* 分组的键：银行卡按机构名，微信 / 支付宝各成一组 */
function groupKey(a) {
  return a.channel === 'bank' ? ((a.bank || '').trim() || '未填写机构') : CHANNEL_LABEL[a.channel];
}

/* 按自定义顺序排列分组键，没记录过的按名称兜底（新机构自动排到最后） */
function orderedGroupKeys(accounts) {
  const keys = [];
  accounts.forEach(a => {
    const k = groupKey(a);
    if (!keys.includes(k)) keys.push(k);
  });
  const rank = k => {
    const i = groupOrder.indexOf(k);
    return i < 0 ? Number.MAX_SAFE_INTEGER : i;
  };
  return keys.sort((x, y) => rank(x) - rank(y) || x.localeCompare(y, 'zh-Hans-CN'));
}

function accountMainValue(a) {
  return a.card_type === 'credit' ? Number(a.credit_used) : Number(a.balance);
}

function matchesSearch(a) {
  if (!searchQuery) return true;
  const tail = a.channel === 'bank' ? (a.card_number || '').slice(-4) : (a.channel_account || '');
  const haystack = [a.bank, a.card_name, a.purpose, tail, CHANNEL_LABEL[a.channel], a.category_name]
    .filter(Boolean).join(' ').toLowerCase();
  return haystack.includes(searchQuery);
}

function currentFiltered() {
  return accountCache.filter(a => {
    if (!matchesSearch(a)) return false;
    if (activeAccountFilter === 'all') return true;
    if (activeAccountFilter === 'wechat' || activeAccountFilter === 'alipay') return a.channel === activeAccountFilter;
    if (activeAccountFilter === 'credit') return a.card_type === 'credit';
    if (activeAccountFilter === 'debit') return a.card_type === 'debit' && a.channel === 'bank';
    return a.channel === 'bank' && a.card_type === 'debit' && (a.debit_class || 'I类卡') === activeAccountFilter;
  });
}

/* ---------- 渲染 ---------- */

function renderAccounts() {
  const count = fn => accountCache.filter(fn).length;

  document.getElementById('countAll').textContent = accountCache.length;
  document.getElementById('countDebit').textContent = count(a => a.card_type === 'debit' && a.channel === 'bank');
  document.getElementById('countCredit').textContent = count(a => a.card_type === 'credit');
  document.getElementById('countClass1').textContent = count(a => a.channel === 'bank' && a.card_type === 'debit' && (a.debit_class || 'I类卡') === 'I类卡');
  document.getElementById('countClass2').textContent = count(a => a.channel === 'bank' && a.card_type === 'debit' && a.debit_class === 'II类卡');
  document.getElementById('countClass3').textContent = count(a => a.channel === 'bank' && a.card_type === 'debit' && a.debit_class === 'III类卡');
  document.getElementById('countWechat').textContent = count(a => a.channel === 'wechat');
  document.getElementById('countAlipay').textContent = count(a => a.channel === 'alipay');
  // 数量为 0 的筛选项视觉降权，避免一排“0”造成噪音
  document.querySelectorAll('#accountFilters .acc-chip').forEach(chip => {
    const n = chip.querySelector('b');
    chip.classList.toggle('is-zero', !!n && n.textContent === '0');
  });

  const assets = accountCache.filter(a => a.card_type === 'debit').reduce((s, a) => s + Number(a.balance), 0);
  const debt = accountCache.filter(a => a.card_type === 'credit').reduce((s, a) => s + Number(a.credit_used), 0);
  const monthUsed = accountCache.reduce((s, a) => s + Number(a.month_used || 0), 0);
  document.getElementById('sumAssets').textContent = money(assets);
  document.getElementById('sumDebt').textContent = money(debt);
  document.getElementById('sumMonthUsed').textContent = money(monthUsed);
  const linked = accountCache.filter(a => Number(a.month_used) > 0).length;
  document.getElementById('sumMonthHint').textContent = linked ? `${linked} 个账户有支出` : '';

  const host = document.getElementById('accountsList');
  const filtered = currentFiltered();
  host.classList.toggle('sort-mode', sortMode);

  if (!accountCache.length) {
    host.innerHTML = `<div class="acc-empty"><b>还没有账户</b><p>点击右上角“添加账户”，可添加银行卡、微信或支付宝。</p></div>`;
    document.getElementById('accountSummary').textContent = '';
    document.getElementById('foldAllBtn').classList.add('hidden');
    return;
  }
  if (!filtered.length) {
    host.innerHTML = `<div class="acc-empty"><b>没有匹配的账户</b><p>换个筛选条件，或清空搜索关键词。</p></div>`;
    document.getElementById('accountSummary').textContent = '0 个账户';
    document.getElementById('foldAllBtn').classList.add('hidden');
    return;
  }

  // 平铺：卡片按用户排定的顺序铺满栅格
  if (!groupMode) {
    const inner = viewMode === 'list' ? renderRow : renderCard;
    host.innerHTML = `<div class="acc-items ${viewMode === 'list' ? 'is-list' : ''} ${sortMode ? 'is-sorting' : ''}">${filtered.map(inner).join('')}</div>`;
    document.getElementById('accountSummary').textContent =
      `${filtered.length} 个账户 · 平铺显示` + (searchQuery ? ` · 搜索“${searchQuery}”` : '');
    document.getElementById('foldAllBtn').classList.add('hidden');
    return;
  }

  const groups = new Map();
  filtered.forEach(a => {
    const key = groupKey(a);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(a);
  });
  // 机构顺序走 group_order，可拖拽调整；未记录的按名称兜底
  const entries = orderedGroupKeys(filtered).map(key => [key, groups.get(key)]);

  document.getElementById('accountSummary').textContent =
    `${filtered.length} 个账户 · ${entries.length} 家机构` + (searchQuery ? ` · 搜索“${searchQuery}”` : '');
  document.getElementById('foldAllBtn').classList.remove('hidden');
  document.getElementById('foldAllBtn').textContent =
    entries.every(([k]) => collapsedGroups.has(k)) ? '全部展开' : '全部收起';

  host.innerHTML = entries.map(([bank, list]) => {
    // 排序模式下强制展开：折叠的组拖不了，也看不到组内卡
    const collapsed = collapsedGroups.has(bank) && !sortMode;
    const sum = list.reduce((s, a) => s + (a.card_type === 'credit' ? -Number(a.credit_used) : Number(a.balance)), 0);
    const body = viewMode === 'list'
      ? `<div class="acc-items is-list">${list.map(renderRow).join('')}</div>`
      : `<div class="acc-items ${sortMode ? 'is-sorting' : ''}">${list.map(renderCard).join('')}</div>`;
    return `<section class="acc-group ${collapsed ? 'collapsed' : ''}" data-group="${escapeHtml(bank)}">
      <header class="acc-group-head"${sortMode ? ' draggable="true" tabindex="0"' : ''} onclick="toggleGroup(this)">
        <span class="chev"><svg viewBox="0 0 24 24"><polyline points="6 9 12 15 18 9"/></svg></span>
        ${sortMode ? `<span class="acc-group-grip" aria-hidden="true"><svg viewBox="0 0 16 16"><circle cx="5.6" cy="4" r="1.3"/><circle cx="10.4" cy="4" r="1.3"/><circle cx="5.6" cy="8" r="1.3"/><circle cx="10.4" cy="8" r="1.3"/><circle cx="5.6" cy="12" r="1.3"/><circle cx="10.4" cy="12" r="1.3"/></svg></span>` : ''}
        <b>${escapeHtml(bank)}</b>
        <small>${list.length} 个账户</small>
        <span class="acc-group-sum">净额 ${money(sum)}</span>
      </header>
      ${body}
    </section>`;
  }).join('');
}

/* ---------- 卡片（网格视图：纯卡面 + 悬停详情） ---------- */

function renderThumb(a) {
  if (a.cover_url) {
    const url = escapeHtml(a.cover_url);
    return `<div class="acc-row-thumb"><img src="${url}" alt="" loading="lazy" onclick="openLightbox('${url}')"></div>`;
  }
  return `<div class="acc-row-thumb"><span>${escapeHtml((a.bank || '账户').slice(0, 2))}</span></div>`;
}

/* 库里存的是 I / II / III，展示时换成罗马数字，和筛选条一致 */
function romanClass(text) {
  return String(text || '').replace(/^III|^II|^I/, m => ({ III: 'Ⅲ', II: 'Ⅱ', I: 'Ⅰ' })[m]);
}

function accountTypeLabel(a) {
  if (a.card_type === 'credit') return '信用卡';
  if (a.channel !== 'bank') return CHANNEL_LABEL[a.channel];
  return romanClass(a.debit_class) || '借记卡';
}

function accountTypeTag(a) {
  const cls = a.card_type === 'credit' ? 'credit' : (a.channel === 'wechat' ? 'wechat' : a.channel === 'alipay' ? 'alipay' : '');
  return `<span class="acc-tag ${cls}">${escapeHtml(accountTypeLabel(a))}</span>`;
}

function accountIdLine(a) {
  if (a.channel === 'bank') {
    return `${escapeHtml(a.bank || '—')} · ${a.card_number ? '•••• ' + escapeHtml(a.card_number.slice(-4)) : '未录入卡号'}`;
  }
  return `${escapeHtml(a.bank || CHANNEL_LABEL[a.channel])} · ${a.channel_account ? escapeHtml(a.channel_account) : '未填写账号'}`;
}

function accountOpsMenu(a) {
  return `<div class="acc-more">
    <button type="button" class="acc-op acc-op-more" aria-label="更多操作" onclick="toggleAccMenu(event, ${a.id})">
      <svg viewBox="0 0 24 24"><circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/></svg>
    </button>
    <div class="acc-menu" id="accMenu-${a.id}">
      <button type="button" onclick="toggleAccount(${a.id})">${a.active ? '停用账户' : '启用账户'}</button>
      <button type="button" class="danger" onclick="removeAccount(${a.id})">删除账户</button>
    </div>
  </div>`;
}

/* 悬停详情层：余额、额度进度、备注与常用操作压在同一张卡上 */
function detailMarkup(a) {
  const credit = a.card_type === 'credit';
  const limit = Number(a.monthly_limit || 0);
  const used = Number(a.month_used || 0);
  const main = accountMainValue(a);
  const worse = credit ? Number(a.credit_used) > 0 : Number(main) < 0;

  let limitHTML;
  if (limit > 0) {
    const pct = Math.min(100, Math.round(used / limit * 100));
    const over = used > limit;
    const warn = !over && pct >= 80;
    limitHTML = `
      <div class="acc-d-sub"><span>月限额 <b>${money(limit)}</b></span><span>已用 <b>${money(used)}</b></span></div>
      <div class="acc-d-bar"><i class="${over ? 'over' : warn ? 'warn' : ''}" style="width:${pct}%"></i></div>
      <div class="acc-d-sub">
        ${over ? `<span>超限 <b class="over">${money(used - limit)}</b></span>` : `<span>剩余 <b>${money(limit - used)}</b></span>`}
        <span>${pct}%</span>
      </div>`;
  } else {
    limitHTML = `<div class="acc-d-sub"><span>月限额 不限</span><span>本月已用 <b>${money(used)}</b></span></div>`;
  }

  const creditLine = credit
    ? `<div class="acc-d-sub"><span>额度 ${money(a.credit_limit)}</span><span>可用 <b>${money(Math.max(0, a.credit_limit - a.credit_used))}</b></span></div>`
    : '';

  return `<div class="acc-detail">
    <div class="acc-d-top">
      <span class="acc-d-badge">${escapeHtml(accountTypeLabel(a))}</span>
      <span class="acc-d-state ${a.active ? '' : 'off'}"><i></i>${a.active ? '启用' : '停用'}</span>
    </div>
    <div class="acc-d-id">
      <b>${escapeHtml(a.card_name)}</b>
      <span>${accountIdLine(a)}</span>
    </div>
    <div class="acc-d-sub acc-d-cat"><span>默认分类 <b class="${a.category_name ? '' : 'neg'}">${escapeHtml(a.category_name || '未关联')}</b></span></div>
    <div class="acc-d-rule"></div>
    <div class="acc-d-body">
      <div class="acc-d-money">
        <span>${credit ? '当前欠款' : '账户余额'}</span>
        <b class="${worse ? 'neg' : ''}">${money(main)}</b>
      </div>
      ${creditLine}
      ${limitHTML}
    </div>
    ${a.purpose ? `<div class="acc-d-note">${escapeHtml(a.purpose)}</div>` : ''}
    <div class="acc-d-ops">
      <button type="button" class="acc-d-op" onclick="event.stopPropagation();openAdjustment(${a.id})">校准</button>
      <button type="button" class="acc-d-op" onclick="event.stopPropagation();editAccount(${a.id})">编辑</button>
      <div class="acc-more">
        <button type="button" class="acc-d-op is-icon" aria-label="更多操作" onclick="event.stopPropagation();toggleAccMenu(event, ${a.id})">···</button>
        <div class="acc-menu" id="accMenu-${a.id}">
          <button type="button" onclick="toggleAccount(${a.id})">${a.active ? '停用账户' : '启用账户'}</button>
          <button type="button" class="danger" onclick="removeAccount(${a.id})">删除账户</button>
        </div>
      </div>
      <button type="button" class="acc-d-op is-pin ${pinnedId === a.id ? 'on' : ''}"
        onclick="event.stopPropagation();togglePin(${a.id})">${pinnedId === a.id ? '取消固定' : '固定'}</button>
    </div>
  </div>`;
}

function renderCard(a) {
  const meta = bankMeta(a);
  const media = a.cover_url
    ? `<div class="acc-face-media" onclick="openLightbox('${escapeHtml(a.cover_url)}')">
         <img src="${escapeHtml(a.cover_url)}" alt="${escapeHtml(a.card_name)} 卡面" loading="lazy">
       </div>`
    : `<div class="acc-face-grad" style="--g1:${meta.g1};--g2:${meta.g2}"></div>
       <span class="acc-face-chip" aria-hidden="true"></span>
       <span class="acc-face-emblem" aria-hidden="true">${escapeHtml(meta.mark)}</span>`;

  return `<article class="acc-card ${a.active ? '' : 'is-off'} ${pinnedId === a.id ? 'is-pinned' : ''}"
      data-id="${a.id}" tabindex="0" draggable="${sortMode ? 'true' : 'false'}"
      role="group" aria-label="${escapeHtml(a.card_name)} ${escapeHtml(a.bank || '')}">
    <div class="acc-face">
      ${media}
      <div class="acc-min">
        <div class="acc-min-top"><span class="acc-min-badge">${escapeHtml(accountTypeLabel(a))}</span></div>
        <div class="acc-min-id">
          <b>${escapeHtml(a.card_name)}</b>
          <span>${accountIdLine(a)}</span>
        </div>
      </div>
      ${detailMarkup(a)}
    </div>
  </article>`;
}

/* ---------- 行（紧凑列表视图） ---------- */

function renderRow(a) {
  const credit = a.card_type === 'credit';
  const limit = Number(a.monthly_limit || 0);
  const used = Number(a.month_used || 0);
  let limitCell;
  if (limit > 0) {
    const pct = Math.round(used / limit * 100);
    const over = used > limit;
    limitCell = `<div class="acc-track"><span class="acc-fill ${over ? 'over' : pct >= 80 ? 'warn' : ''}" style="width:${Math.min(100, pct)}%"></span></div>
      <small class="${over ? 'over' : ''}">${over ? '超限 ' + money(used - limit) : '剩余 ' + money(limit - used)} · ${pct}%</small>`;
  } else {
    limitCell = `<small class="none">月限额不限 · 已用 ${money(used)}</small>`;
  }
  return `<article class="acc-row ${a.active ? '' : 'is-off'}" data-id="${a.id}">
    ${renderThumb(a)}
    <div class="acc-row-id">
      <b>${escapeHtml(a.card_name)}</b>
      <small>${accountIdLine(a)}${a.purpose ? ' · ' + escapeHtml(a.purpose) : ''} · 分类 ${escapeHtml(a.category_name || '未关联')}</small>
    </div>
    ${accountTypeTag(a)}
    <div class="acc-row-bal ${credit && Number(a.credit_used) > 0 ? 'red' : ''}">${money(accountMainValue(a))}</div>
    <div class="acc-row-limit">${limitCell}</div>
    <div class="acc-foot">
      <div class="acc-ops">
        <button type="button" class="acc-op" onclick="openAdjustment(${a.id})">校准</button>
        <button type="button" class="acc-op" onclick="editAccount(${a.id})">编辑</button>
        ${accountOpsMenu(a)}
      </div>
    </div>
  </article>`;
}

/* ---------- 轻提示 ---------- */

let toastTimer = null;
function toast(msg) {
  let el = document.getElementById('accToast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'accToast';
    el.className = 'acc-toast';
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 1800);
}

/* ---------- 固定（触屏用） ---------- */

function togglePin(id) {
  pinnedId = pinnedId === id ? null : id;
  renderAccounts();
}

/* ---------- 排序模式 ----------
   两种拖拽对象：
   · 机构标题 → 调整机构之间的顺序（纵向一维）
   · 卡片    → 调整同一组内（平铺时是全组）的先后
   两者共用一套表达：被拖元素脱离布局，原位留一个虚线占位槽，
   槽在哪、松手就落在哪；其余元素实时让位。
   ------------------------------------------------------------ */

const dragState = {
  mode: '',        // 'card' | 'group'
  el: null,        // 正在拖的卡 / 分组
  container: null, // 卡片：所属 .acc-items；机构：#accountsList
  grid: null,      // 卡片网格度量（拖拽开始时量一次）
  slots: null,     // 机构：各分组的矩形快照
  elHeight: 0,     // 机构：被拖组的原始高度（脱离布局后 offsetHeight 会变 0）
  from: 0,         // 起始格位
  index: null,     // 落点格位
  outside: false,  // 卡片被拖出了本组范围（松手即取消）
  cancelled: false, // 按 Esc 主动取消本次拖拽
  scrollY: 0,      // 起始滚动位置
  slot: null,      // 虚线占位槽
  endedAt: 0
};

function cardContainer(card) {
  return card.closest('.acc-items');
}

function setSort(on) {
  if (sortMode === on) return;
  sortMode = on;
  pinnedId = null;
  closeAllMenus();
  if (on) {
    // 列表视图里卡片是一行一行的，拖拽手感差；进排序时临时切网格，退出后还原
    if (viewMode !== 'grid') {
      sortPrevView = viewMode;
      viewMode = 'grid';
      syncViewButtons();
    }
  } else if (sortPrevView) {
    viewMode = sortPrevView;
    sortPrevView = null;
    syncViewButtons();
  }
  const btn = document.getElementById('accountSortToggle');
  btn.classList.toggle('on', on);
  btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  btn.querySelector('span').textContent = on ? '完成' : '排序';
  document.getElementById('accountSortTip').classList.toggle('on', on);
  updateSortTip();
  renderAccounts();
}

function updateSortTip() {
  const tip = document.getElementById('accountSortTip');
  tip.innerHTML = groupMode
    ? '<i></i>拖动机构标题调整机构顺序<em>·</em>拖动卡片调整组内顺序<em>·</em>松手保存<em>·</em>按 <kbd>Esc</kbd> 退出'
    : '<i></i>拖动卡片，放进虚线空位即可<em>·</em>松手保存<em>·</em>按 <kbd>Esc</kbd> 退出';
}

function measureGrid(items) {
  const cards = Array.from(items.querySelectorAll(':scope > .acc-card'));
  if (!cards.length) return null;
  const cs = getComputedStyle(items);
  const r0 = cards[0].getBoundingClientRect();
  let cols = 1;
  while (cols < cards.length && Math.abs(cards[cols].getBoundingClientRect().top - r0.top) < 4) cols++;
  return {
    left: r0.left, top: r0.top, w: r0.width, h: r0.height,
    gapX: parseFloat(cs.columnGap) || 0,
    gapY: parseFloat(cs.rowGap) || 0,
    cols, n: cards.length
  };
}

/* 落点格位：把网格当规整行列来读，鼠标在哪一格就插到哪一格 */
function slotIndexAt(x, y) {
  const m = dragState.grid;
  if (!m) return 0;
  let col = Math.floor((x - m.left + m.gapX / 2) / (m.w + m.gapX));
  let row = Math.floor((y - m.top + m.gapY / 2) / (m.h + m.gapY));
  col = Math.max(0, Math.min(m.cols - 1, col));
  row = Math.max(0, row);
  return Math.min(m.n, row * m.cols + col);
}

/* 是否还在本组网格范围内。拖出这个范围视为“取消”，不把卡挪到别的机构去 */
function insideGrid(x, y, pad = 0) {
  const m = dragState.grid;
  if (!m) return false;
  const rows = Math.ceil(m.n / m.cols);
  const right = m.left + m.cols * (m.w + m.gapX) - m.gapX;
  const bottom = m.top + rows * (m.h + m.gapY) - m.gapY;
  return x >= m.left - pad && x <= right + pad && y >= m.top - pad && y <= bottom + pad;
}

function slotEl(isGroup) {
  if (!dragState.slot) {
    dragState.slot = document.createElement('div');
  }
  dragState.slot.className = isGroup ? 'acc-drop-slot is-group' : 'acc-drop-slot';
  return dragState.slot;
}

/* 被拖的卡已脱离布局，所以格位就是插入位置，不再做 -1 修正 */
function placeSlot(i) {
  const host = dragState.container;
  if (!host) return;
  const s = slotEl(false);
  s.style.height = '';
  const cards = Array.from(host.querySelectorAll(':scope > .acc-card')).filter(el => el !== dragState.el);
  const ref = cards[Math.min(i, cards.length)] || null;
  if (ref) {
    if (ref.previousElementSibling !== s || s.parentNode !== host) host.insertBefore(s, ref);
  } else if (s.parentNode !== host || s.nextElementSibling) {
    host.appendChild(s);
  }
}

/* 机构是纵向单列，用中线判断插入位置；快照同样取拖拽开始那一刻 */
function groupSlotIndexAt(y) {
  const list = (dragState.slots || []).filter(x => x.el !== dragState.el);
  for (let i = 0; i < list.length; i++) {
    const r = list[i].r;
    if (y < r.top + r.height / 2) return i;
  }
  return list.length;
}

function placeGroupSlot(i) {
  const host = dragState.container;
  if (!host) return;
  const s = slotEl(true);
  s.style.height = (dragState.elHeight || 0) + 'px';
  const groups = Array.from(host.querySelectorAll(':scope > .acc-group')).filter(el => el !== dragState.el);
  const ref = groups[Math.min(i, groups.length)] || null;
  if (ref) {
    if (ref.previousElementSibling !== s || s.parentNode !== host) host.insertBefore(s, ref);
  } else if (s.parentNode !== host || s.nextElementSibling) {
    host.appendChild(s);
  }
}

function syncScroll() {
  if (!dragState.el) return;
  const dy = window.scrollY - dragState.scrollY;
  if (!dy) return;
  if (dragState.grid) dragState.grid.top -= dy;
  if (dragState.slots) {
    dragState.slots.forEach(s => {
      s.r = { ...s.r, top: s.r.top - dy, bottom: s.r.bottom - dy };
    });
  }
  dragState.scrollY = window.scrollY;
}

function startCardDrag(card, e) {
  const container = cardContainer(card);
  const grid = container ? measureGrid(container) : null;
  if (!container || !grid) { e.preventDefault(); return; }

  const all = Array.from(container.querySelectorAll(':scope > .acc-card'));
  dragState.mode = 'card';
  dragState.el = card;
  dragState.container = container;
  dragState.grid = grid;
  dragState.slots = null;
  dragState.from = all.indexOf(card);
  dragState.index = null;
  dragState.scrollY = window.scrollY;

  container.classList.add('is-sorting');
  const r = card.getBoundingClientRect();
  e.dataTransfer.effectAllowed = 'move';
  e.dataTransfer.setData('text/plain', card.dataset.id);
  try { e.dataTransfer.setDragImage(card, e.clientX - r.left, e.clientY - r.top); } catch (err) {}
  // 先让拖影拍到卡面，再把卡从布局里摘出去
  setTimeout(() => {
    if (dragState.el !== card) return;
    card.classList.add('is-drag');
    if (dragState.index == null) {
      dragState.index = dragState.from;
      placeSlot(dragState.from);
    }
  }, 0);
  closeAllMenus();
}

function startGroupDrag(section, e) {
  const host = document.getElementById('accountsList');
  const sections = Array.from(host.querySelectorAll(':scope > .acc-group'));
  dragState.mode = 'group';
  dragState.el = section;
  dragState.container = host;
  dragState.grid = null;
  dragState.slots = sections.map(el => ({ el, r: el.getBoundingClientRect() }));
  dragState.elHeight = section.offsetHeight;
  dragState.from = sections.indexOf(section);
  dragState.index = null;
  dragState.scrollY = window.scrollY;

  host.classList.add('is-sorting');
  const r = section.getBoundingClientRect();
  e.dataTransfer.effectAllowed = 'move';
  e.dataTransfer.setData('text/plain', section.dataset.group || '');
  try { e.dataTransfer.setDragImage(section, e.clientX - r.left, e.clientY - r.top); } catch (err) {}
  setTimeout(() => {
    if (dragState.el !== section) return;
    section.classList.add('is-drag');
    if (dragState.index == null) {
      dragState.index = dragState.from;
      placeGroupSlot(dragState.from);
    }
  }, 0);
  closeAllMenus();
}

function bindReorder() {
  const host = document.getElementById('accountsList');

  window.addEventListener('scroll', syncScroll, true);

  host.addEventListener('dragstart', e => {
    if (!sortMode) { e.preventDefault(); return; }
    const el = e.target;
    if (!el || !el.closest) { e.preventDefault(); return; }
    const head = el.closest('.acc-group-head');
    if (head) {
      const section = head.closest('.acc-group');
      if (section) startGroupDrag(section, e);
      return;
    }
    const card = el.closest('.acc-card');
    if (card) startCardDrag(card, e);
  });

  host.addEventListener('dragover', e => {
    if (!dragState.el) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    syncScroll();
    if (dragState.mode === 'group') {
      const gi = groupSlotIndexAt(e.clientY);
      if (gi !== dragState.index) {
        dragState.index = gi;
        placeGroupSlot(gi);
      }
      return;
    }
    if (!insideGrid(e.clientX, e.clientY, 40)) {
      // 拖到本组之外：占位槽变淡，暗示松手不会落位
      dragState.outside = true;
      if (dragState.slot) dragState.slot.classList.add('is-off');
      return;
    }
    dragState.outside = false;
    if (dragState.slot) dragState.slot.classList.remove('is-off');
    const i = slotIndexAt(e.clientX, e.clientY);
    if (i !== dragState.index) {
      dragState.index = i;
      placeSlot(i);
    }
  });

  host.addEventListener('drop', e => { if (dragState.el) e.preventDefault(); });

  host.addEventListener('dragend', () => {
    if (!dragState.el) return;
    const el = dragState.el;
    const mode = dragState.mode;
    const container = dragState.container;
    const from = dragState.from;
    const to = dragState.index;
    const outside = dragState.outside;
    const cancelled = dragState.cancelled;

    dragState.el = null;
    dragState.mode = '';
    dragState.container = null;
    dragState.grid = null;
    dragState.slots = null;
    dragState.elHeight = 0;
    dragState.outside = false;
    dragState.cancelled = false;
    dragState.index = null;
    dragState.endedAt = Date.now();
    el.classList.remove('is-drag');
    if (dragState.slot && dragState.slot.parentNode) dragState.slot.parentNode.removeChild(dragState.slot);
    dragState.slot = null;
    document.querySelectorAll('.acc-items.is-sorting, #accountsList.is-sorting')
      .forEach(node => node.classList.remove('is-sorting'));

    // 越界 / Esc：给出可理解的反馈，而不是只有“没反应”
    if (cancelled) {
      toast('已取消排序：本次拖拽没有改动顺序', 'warn');
      renderAccounts();
      return;
    }
    if (to == null) { renderAccounts(); return; }

    // 机构：按新顺序写 group_order，被筛选掉的机构保持原位
    if (mode === 'group') {
      const key = el.dataset.group;
      const keys = Array.from(container.querySelectorAll(':scope > .acc-group'))
        .filter(x => x !== el)
        .map(x => x.dataset.group);
      if (to === from) { renderAccounts(); return; }
      keys.splice(Math.max(0, Math.min(to, keys.length)), 0, key);
      announce(`机构「${key}」已移动到第 ${to + 1} 位`);
      saveGroupOrder(visibleGroupOrder(keys));
      return;
    }

    // 卡片：只重排它所在容器内的顺序，其他机构的卡不受影响
    if (outside) {
      toast('已取消排序：请把卡片放到网格内', 'warn');
      renderAccounts();
      return;
    }
    const id = Number(el.dataset.id);
    const ids = Array.from(container.querySelectorAll(':scope > .acc-card'))
      .filter(x => x !== el)
      .map(x => Number(x.dataset.id));
    if (to === from) { renderAccounts(); return; }
    ids.splice(Math.max(0, Math.min(to, ids.length)), 0, id);
    announce(`账户已移动到第 ${to + 1} 位`);
    saveSlotOrder(ids);
  });

  // Esc 取消拖拽：键盘与触控板用户也能退出，而不是被动等待松手
  window.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || !dragState.el) return;
    dragState.cancelled = true;
    dragState.outside = true;
    if (dragState.slot) dragState.slot.classList.add('is-off');
    e.preventDefault();
  });

  // 触屏：点按卡片固定/收起详情（拖拽在触屏不可用，顺序改用菜单里的前移后移）
  host.addEventListener('click', e => {
    if (sortMode) return;
    if (Date.now() - dragState.endedAt < 260) return;
    if (e.target.closest('.acc-detail')) return;
    const card = e.target.closest('.acc-card');
    if (!card) return;
    if (!window.matchMedia('(hover: none)').matches) return;
    togglePin(Number(card.dataset.id));
  });
}

/* 把「这批账户的新顺序」写回完整列表：这批之外的账户保持原来的槽位不动。
   分组排序时传的就是某一组内的 id，所以其他机构的卡不会被牵动。 */
async function saveSlotOrder(idsInOrder) {
  const backup = accountCache.slice();
  const byId = new Map(accountCache.map(a => [a.id, a]));
  const vis = new Set(idsInOrder);
  let k = 0;
  accountCache = accountCache.map(a => vis.has(a.id) ? byId.get(idsInOrder[k++]) : a);
  const ids = accountCache.map(a => a.id);
  renderAccounts();
  try {
    await api('/api/accounts/reorder', { method: 'POST', body: JSON.stringify({ ids }) });
    toast('顺序已保存');
  } catch (err) {
    accountCache = backup;
    renderAccounts();
    alert('顺序保存失败：' + err.message);
  }
}

/* 可见机构的新顺序回填到完整机构列表：被筛选掉的机构不动 */
function visibleGroupOrder(visibleKeys) {
  const all = orderedGroupKeys(accountCache);
  const vis = new Set(visibleKeys);
  let k = 0;
  return all.map(key => vis.has(key) ? visibleKeys[k++] : key);
}

async function saveGroupOrder(keys) {
  const backup = groupOrder.slice();
  groupOrder = keys.slice();
  renderAccounts();
  try {
    await api('/api/group-order', { method: 'POST', body: JSON.stringify({ names: groupOrder }) });
    toast('机构顺序已保存');
  } catch (err) {
    groupOrder = backup;
    renderAccounts();
    alert('机构顺序保存失败：' + err.message);
  }
}

/* 键盘：Alt + ↑ / ↓ 微调一位，兜底所有环境 */
function nudgeOrder(id, dir) {
  const card = document.querySelector(`.acc-card[data-id="${id}"]`);
  if (!card) return;
  const container = cardContainer(card);
  if (!container) return;
  const ids = Array.from(container.querySelectorAll(':scope > .acc-card')).map(el => Number(el.dataset.id));
  const from = ids.indexOf(id);
  const to = from + dir;
  if (from < 0 || to < 0 || to >= ids.length) return;
  ids.splice(from, 1);
  ids.splice(to, 0, id);
  saveSlotOrder(ids);
}

function nudgeGroup(key, dir) {
  const keys = orderedGroupKeys(accountCache);
  const from = keys.indexOf(key);
  const to = from + dir;
  if (from < 0 || to < 0 || to >= keys.length) return;
  keys.splice(from, 1);
  keys.splice(to, 0, key);
  saveGroupOrder(keys);
}

document.addEventListener('keydown', e => {
  if (!sortMode || !e.altKey) return;
  if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
  const target = e.target;
  if (!target || !target.closest) return;
  const head = target.closest('.acc-group-head');
  if (head) {
    e.preventDefault();
    nudgeGroup(head.closest('.acc-group').dataset.group, e.key === 'ArrowUp' ? -1 : 1);
    return;
  }
  const card = target.closest('.acc-card');
  if (!card) return;
  e.preventDefault();
  nudgeOrder(Number(card.dataset.id), e.key === 'ArrowUp' ? -1 : 1);
});

/* ---------- 分组折叠 ---------- */

function toggleGroup(head) {
  if (sortMode) return;      // 排序模式下点组头不折叠，避免误操作
  const section = head.parentElement;
  const key = section.dataset.group;
  section.classList.toggle('collapsed');
  if (section.classList.contains('collapsed')) collapsedGroups.add(key);
  else collapsedGroups.delete(key);
  persistCollapsed();
  const all = document.querySelectorAll('.acc-group');
  document.getElementById('foldAllBtn').textContent =
    all.length && Array.from(all).every(x => x.classList.contains('collapsed')) ? '全部展开' : '全部收起';
}

function toggleAllGroups() {
  const groups = document.querySelectorAll('.acc-group');
  if (!groups.length) return;
  const allCollapsed = Array.from(groups).every(x => x.classList.contains('collapsed'));
  groups.forEach(g => {
    const key = g.dataset.group;
    g.classList.toggle('collapsed', !allCollapsed);
    if (!allCollapsed) collapsedGroups.add(key);
    else collapsedGroups.delete(key);
  });
  persistCollapsed();
  document.getElementById('foldAllBtn').textContent = allCollapsed ? '全部收起' : '全部展开';
}

function persistCollapsed() {
  try { localStorage.setItem(LS_COLLAPSED, JSON.stringify(Array.from(collapsedGroups))); } catch (e) {}
}

/* ---------- 更多菜单 ---------- */

function toggleAccMenu(event, id) {
  event.stopPropagation();
  const menu = document.getElementById(`accMenu-${id}`);
  const wasOpen = menu.classList.contains('open');
  closeAllMenus();
  if (!wasOpen) menu.classList.add('open');
}

function closeAllMenus() {
  document.querySelectorAll('.acc-menu.open').forEach(m => m.classList.remove('open'));
}

/* ---------- 图片放大 ---------- */

function openLightbox(url) {
  if (sortMode) return;   // 排序模式下点卡面不该弹图
  const box = document.getElementById('accLightbox');
  document.getElementById('accLightboxImg').src = url;
  box.classList.add('open');
}

function closeLightbox() {
  const box = document.getElementById('accLightbox');
  if (!box.classList.contains('open')) return;
  box.classList.remove('open');
  document.getElementById('accLightboxImg').src = '';
}

/* ---------- 表单 ---------- */

function applyChannelUI() {
  const channel = document.getElementById('accountChannel').value;
  const isBank = channel === 'bank';
  const credit = isBank && document.getElementById('cardType').value === 'credit';
  document.getElementById('bankLabel').textContent = isBank ? '开户银行' : '机构名称';
  document.getElementById('cardNumberWrap').classList.toggle('hidden', !isBank);
  document.getElementById('cardTypeWrap').classList.toggle('hidden', !isBank);
  document.getElementById('channelAccountWrap').classList.toggle('hidden', isBank);
  document.getElementById('debitClassWrap').classList.toggle('hidden', !isBank || credit);
  document.getElementById('balanceWrap').classList.toggle('hidden', credit);
  document.getElementById('creditLimitWrap').classList.toggle('hidden', !credit);
  document.getElementById('creditUsedWrap').classList.toggle('hidden', !credit);
}

async function openAccountForm(a = null) {
  try {
    await refreshAccountCategories();
  } catch (err) { /* 分类下拉刷新失败时继续用缓存 */ }
  if (!accountCategoryCache.length) {
    if (confirm('新建银行卡 / 账户必须先关联一个分类，目前还没有任何分类。\n\n是否现在前往「账单 → 分类管理」添加分类？')) {
      location.href = '/transactions?openCategories=1';
    }
    return;
  }
  document.getElementById('accountForm').reset();
  document.getElementById('accountId').value = a ? a.id : '';
  document.getElementById('accountModalTitle').textContent = a ? '编辑账户' : '添加账户';
  document.getElementById('accountChannel').value = a ? (a.channel || 'bank') : 'bank';
  document.getElementById('bankName').value = a ? (a.bank || '') : '';
  document.getElementById('cardName').value = a ? (a.card_name || '') : '';
  document.getElementById('cardNumber').value = a ? (a.card_number || '') : '';
  document.getElementById('channelAccount').value = a ? (a.channel_account || '') : '';
  document.getElementById('accountCategory').value = a && a.category_id ? String(a.category_id) : '';
  document.getElementById('cardType').value = a ? (a.card_type || 'debit') : 'debit';
  document.getElementById('debitClass').value = a ? (a.debit_class || 'I类卡') : 'I类卡';
  document.getElementById('balanceMode').value = a ? (a.balance_mode || 'auto') : 'auto';
  document.getElementById('balance').value = a ? a.balance : 0;
  document.getElementById('creditLimit').value = a ? a.credit_limit : 0;
  document.getElementById('creditUsed').value = a ? a.credit_used : 0;
  document.getElementById('monthlyLimit').value = a && Number(a.monthly_limit) > 0 ? a.monthly_limit : '';
  document.getElementById('purpose').value = a ? (a.purpose || '') : '';
  document.getElementById('accountActive').checked = a ? !!a.active : true;

  coverOriginal = a ? (a.cover_url || '') : '';
  coverRemoved = false;
  if (previewObjectUrl) { URL.revokeObjectURL(previewObjectUrl); previewObjectUrl = ''; }
  document.getElementById('coverFile').value = '';
  updateCoverThumb(coverOriginal, a ? a.card_name : '');
  applyChannelUI();
  openModal('accountModal');
}

function updateCoverThumb(url, alt) {
  const thumb = document.getElementById('coverThumb');
  const removeBtn = document.getElementById('coverRemoveBtn');
  if (url) {
    thumb.innerHTML = `<img src="${escapeHtml(url)}" alt="${escapeHtml(alt || '封面')}">`;
    removeBtn.classList.remove('hidden');
  } else {
    thumb.innerHTML = '<span class="ph">暂无封面</span>';
    removeBtn.classList.add('hidden');
  }
}

function onCoverPicked(e) {
  const file = e.target.files[0];
  if (!file) return;
  if (!COVER_TYPES.includes(file.type)) {
    alert('仅支持 JPG、PNG、WEBP、GIF 格式的图片');
    e.target.value = '';
    return;
  }
  if (file.size > COVER_MAX) {
    alert('图片不能超过 5MB');
    e.target.value = '';
    return;
  }
  coverRemoved = false;
  if (previewObjectUrl) URL.revokeObjectURL(previewObjectUrl);
  previewObjectUrl = URL.createObjectURL(file);
  updateCoverThumb(previewObjectUrl, file.name);
}

function markCoverRemoved() {
  coverRemoved = true;
  document.getElementById('coverFile').value = '';
  updateCoverThumb('', '');
}

function editAccount(id) {
  const account = accountCache.find(a => a.id === id);
  if (account) openAccountForm(account);
}

async function saveAccount(e) {
  e.preventDefault();
  const id = document.getElementById('accountId').value;
  const channel = document.getElementById('accountChannel').value;
  const categoryId = document.getElementById('accountCategory').value;
  if (!categoryId) {
    alert('请选择关联分类');
    document.getElementById('accountCategory').focus();
    return;
  }
  const payload = {
    channel,
    category_id: Number(categoryId),
    bank: document.getElementById('bankName').value.trim(),
    card_name: document.getElementById('cardName').value.trim(),
    card_number: document.getElementById('cardNumber').value.replace(/\s+/g, ''),
    channel_account: document.getElementById('channelAccount').value.trim(),
    card_type: channel === 'bank' ? document.getElementById('cardType').value : 'debit',
    debit_class: document.getElementById('debitClass').value,
    balance_mode: document.getElementById('balanceMode').value,
    balance: Number(document.getElementById('balance').value || 0),
    credit_limit: Number(document.getElementById('creditLimit').value || 0),
    credit_used: Number(document.getElementById('creditUsed').value || 0),
    monthly_limit: Number(document.getElementById('monthlyLimit').value || 0),
    purpose: document.getElementById('purpose').value.trim(),
    active: document.getElementById('accountActive').checked ? 1 : 0,
  };
  const submit = document.getElementById('accountSubmit');
  submit.disabled = true;
  let accountId = id;
  try {
    const result = await api(id ? `/api/accounts/${id}` : '/api/accounts', {
      method: id ? 'PUT' : 'POST',
      body: JSON.stringify(payload),
    });
    accountId = id || result.id;
  } catch (err) {
    submit.disabled = false;
    alert(err.message);
    return;
  }
  try {
    const file = document.getElementById('coverFile').files[0];
    if (file) {
      await uploadCover(accountId, file);
    } else if (coverRemoved && id) {
      await api(`/api/accounts/${accountId}/cover`, { method: 'DELETE' });
    }
  } catch (err) {
    alert('账户已保存，但封面处理失败：' + err.message);
  }
  submit.disabled = false;
  closeModal('accountModal');
  await refreshAccounts();
}

async function uploadCover(accountId, file) {
  const body = new FormData();
  body.append('file', file);
  const res = await fetch(`/api/accounts/${accountId}/cover`, { method: 'POST', body });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || '封面上传失败');
  return data;
}

/* ---------- 账户操作 ---------- */

async function toggleAccount(id) {
  const account = accountCache.find(a => a.id === id);
  if (!account) return;
  closeAllMenus();
  try {
    await api(`/api/accounts/${id}`, {
      method: 'PUT',
      body: JSON.stringify({ active: account.active ? 0 : 1 }),
    });
    await refreshAccounts();
  } catch (err) {
    alert(err.message);
  }
}

async function removeAccount(id) {
  const account = accountCache.find(a => a.id === id);
  closeAllMenus();
  const ok = await confirmDialog({
    title: '删除账户',
    text: `将删除「${account ? account.card_name : '该账户'}」。若账户已有历史账单或转账记录，系统会拒绝删除，此时建议改为停用。`,
    okText: '删除',
  });
  if (!ok) return;
  try {
    await api(`/api/accounts/${id}`, { method: 'DELETE' });
    await refreshAccounts();
  } catch (err) {
    alert(err.message);
  }
}

function confirmDialog({ title, text, okText = '确认' }) {
  document.getElementById('confirmTitle').textContent = title;
  document.getElementById('confirmText').textContent = text;
  document.getElementById('confirmOk').textContent = okText;
  document.getElementById('confirmBackdrop').classList.add('open');
  return new Promise(resolve => { confirmResolver = resolve; });
}

function resolveConfirm(value) {
  document.getElementById('confirmBackdrop').classList.remove('open');
  if (confirmResolver) {
    confirmResolver(value);
    confirmResolver = null;
  }
}

/* ---------- 余额校准 ---------- */

function openAdjustment(id) {
  const account = accountCache.find(a => a.id === id);
  if (!account) return;
  document.getElementById('adjustId').value = id;
  document.getElementById('adjustFields').innerHTML = account.card_type === 'credit'
    ? `<label class="adjust-field">当前信用卡欠款<input id="adjustCreditUsed" type="number" step="0.01" value="${Number(account.credit_used)}"></label>`
    : `<label class="adjust-field">当前账户余额<input id="adjustBalance" type="number" step="0.01" value="${Number(account.balance)}"></label>`;
  openModal('adjustModal');
}

async function saveAdjustment(e) {
  e.preventDefault();
  const id = document.getElementById('adjustId').value;
  const account = accountCache.find(a => a.id == id);
  if (!account) return;
  const body = account.card_type === 'credit'
    ? { credit_used: Number(document.getElementById('adjustCreditUsed').value) }
    : { balance: Number(document.getElementById('adjustBalance').value) };
  try {
    await api(`/api/accounts/${id}/adjust`, { method: 'POST', body: JSON.stringify(body) });
    closeModal('adjustModal');
    await refreshAccounts();
  } catch (err) {
    alert(err.message);
  }
}
