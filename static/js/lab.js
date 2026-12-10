let labMeta = { expense_categories: [], accounts: [], moods: [] };
let labTab = 'cooling';
let coolingCache = null;
let moodCache = null;
let parallelCache = null;
let parallelLoaded = false;
let challengeCache = null;
let capsuleCache = null;
let sbtiCache = null;

const $ = id => document.getElementById(id);

async function initLab() {
  labMeta = await api('/api/meta');
  $('moodMonth').value = currentMonth();
  fillCoolingSelects();
  fillChallengeCategories();
  bindLabEvents();

  let saved = 'cooling';
  try { saved = localStorage.getItem('ledger.lab.tab') || 'cooling'; } catch (e) {}
  switchLabTab(saved, false);
  await Promise.all([loadCooling(), loadChallenges()]);
  if (saved === 'mood') await loadMood();
  if (saved === 'parallel') await loadParallel();
  if (saved === 'capsule') await loadCapsules();
}

function bindLabEvents() {
  $('labTabs').addEventListener('click', e => {
    const btn = e.target.closest('button[data-tab]');
    if (btn) switchLabTab(btn.dataset.tab);
  });
  $('coolingForm').addEventListener('submit', saveCooling);
  $('challengeForm').addEventListener('submit', saveChallenge);
  $('capsuleForm').addEventListener('submit', saveCapsule);
  $('moodMonth').addEventListener('change', loadMood);
  ['parallelCategory', 'parallelReduce', 'parallelReturn', 'parallelYears'].forEach(id => {
    $(id).addEventListener('input', renderParallel);
    $(id).addEventListener('change', renderParallel);
  });
  $('parallelRandom').addEventListener('click', randomParallel);
  window.addEventListener('resize', () => {
    if (labTab === 'parallel' && parallelCache) renderParallelChart();
  });
}

function switchLabTab(tab, load = true) {
  labTab = ['cooling', 'mood', 'parallel', 'capsule'].includes(tab) ? tab : 'cooling';
  try { localStorage.setItem('ledger.lab.tab', labTab); } catch (e) {}
  document.querySelectorAll('#labTabs button[data-tab]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.tab === labTab);
  });
  $('labCooling').classList.toggle('hidden', labTab !== 'cooling');
  $('labMood').classList.toggle('hidden', labTab !== 'mood');
  $('labParallel').classList.toggle('hidden', labTab !== 'parallel');
  $('labCapsule').classList.toggle('hidden', labTab !== 'capsule');
  if (!load) return;
  if (labTab === 'mood' && !moodCache) loadMood();
  if (labTab === 'parallel') {
    if (!parallelLoaded) loadParallel();
    else renderParallel();
  }
  if (labTab === 'capsule' && !capsuleCache) loadCapsules();
}

function fillCoolingSelects() {
  $('coolingCategory').innerHTML = labMeta.expense_categories
    .map(c => `<option>${escapeHtml(c)}</option>`).join('');
  $('coolingAccount').innerHTML = '<option value="">不关联账户</option>' + labMeta.accounts
    .map(a => `<option value="${a.id}">${escapeHtml(a.bank + ' · ' + a.card_name)}${a.card_type === 'credit' ? '（信用卡）' : ''}</option>`)
    .join('');
}

function fillChallengeCategories() {
  $('challengeCategory').innerHTML = '<option value="">任意支出</option>' + labMeta.expense_categories
    .map(c => `<option>${escapeHtml(c)}</option>`).join('');
}

/* ---------------- 冷静室 ---------------- */
async function loadCooling() {
  try {
    coolingCache = await api('/api/lab/cooling');
    renderCooling(coolingCache);
  } catch (e) {
    alert(e.message);
  }
}

function renderCooling(data) {
  const s = data.summary;
  $('coolingCount').textContent = `${s.cooling_count} 件`;
  $('coolingLocked').textContent = `锁定 ${money(s.locked_amount)}`;
  $('coolingReady').textContent = `${s.ready_count} 件`;
  $('coolingSavedMonth').textContent = money(s.saved_month);
  $('coolingSavedTotal').textContent = money(s.saved_total);
  $('coolingStreak').textContent = `连续忍住 ${s.streak} 次`;
  if (s.next_milestone) {
    const left = Math.max(0, s.next_milestone - s.saved_total);
    $('coolingMilestone').textContent = `距离 ${money(s.next_milestone)} 还差 ${money(left)}`;
    $('coolingMilestoneText').textContent = `下一个里程碑 ${money(s.next_milestone)}`;
  } else {
    $('coolingMilestone').textContent = s.saved_total > 0 ? '已经省下不少了' : '还没有省下记录';
    $('coolingMilestoneText').textContent = s.saved_total > 0 ? '继续把想买的东西放进来' : '放一件想买的东西进来试试';
  }
  $('coolingMilestoneBar').style.width = `${Math.max(0, Math.min(100, s.milestone_percent || 0))}%`;

  const active = data.items.filter(i => i.status === 'cooling');
  const history = data.items.filter(i => i.status !== 'cooling')
    .sort((a, b) => String(b.decided_date || '').localeCompare(String(a.decided_date || '')));
  $('coolingActive').innerHTML = active.length
    ? active.map(coolingCard).join('')
    : `<div class="lab-empty">还没有正在冷却的东西。<br>下次想买但犹豫时，先放一件进来，过几天再决定。</div>`;
  $('coolingHistory').innerHTML = history.length
    ? history.slice(0, 12).map(coolingHistoryRow).join('')
    : '<div class="lab-empty">还没有决定记录。</div>';
}

function coolingCard(item) {
  const progress = item.ready ? 100 : Math.max(4, 100 - (item.days_left / item.cooling_days) * 100);
  const account = item.bank ? `${item.bank} · ${item.card_name}` : '不关联账户';
  const ringText = item.ready ? '✓' : item.days_left;
  const ringSmall = item.ready ? '可以了' : '天';
  const actions = item.ready
    ? `<button class="btn btn-primary" type="button" onclick="decideCooling(${item.id},'skipped')">忍住了</button>
       <button class="btn btn-secondary" type="button" onclick="decideCooling(${item.id},'bought')">还是买了</button>`
    : `<button class="btn btn-secondary" type="button" onclick="decideCooling(${item.id},'skipped')">提前忍住</button>
       <button class="btn btn-ghost lab-del" type="button" onclick="deleteCooling(${item.id})">移除</button>`;
  return `<article class="cooling-card ${item.ready ? 'is-ready' : ''}">
    <div class="cooling-ring" style="--p:${progress}%"><div><b>${ringText}</b><small>${ringSmall}</small></div></div>
    <div class="cooling-body">
      <div class="cooling-title"><strong>${escapeHtml(item.name)}</strong><span class="cooling-money">${money(item.amount)}</span></div>
      <div class="cooling-meta">${escapeHtml(item.category)} · ${escapeHtml(account)} · ${item.cooling_days} 天冷静期</div>
      ${item.note ? `<div class="cooling-note">${escapeHtml(item.note)}</div>` : ''}
      <div class="cooling-date">${item.ready ? '冷静期已结束，可以决定了' : `预计 ${escapeHtml(item.unlock_date)} 解锁`}</div>
    </div>
    <div class="cooling-actions">${actions}</div>
  </article>`;
}

function coolingHistoryRow(item) {
  const bought = item.status === 'bought';
  return `<div class="cooling-history-row">
    <span class="cooling-history-badge ${bought ? 'is-bought' : 'is-skipped'}">${bought ? '买了' : '忍住'}</span>
    <span class="cooling-history-name">${escapeHtml(item.name)}</span>
    <span class="cooling-history-amount ${bought ? '' : 'green'}">${bought ? '-' : '+'}${money(item.amount)}</span>
    <span class="cooling-history-date">${escapeHtml(item.decided_date || '')}</span>
  </div>`;
}

function openCoolingForm() {
  $('coolingForm').reset();
  $('coolingDays').value = '3';
  fillCoolingSelects();
  openModal('coolingModal');
  setTimeout(() => $('coolingName').focus(), 30);
}

async function saveCooling(e) {
  e.preventDefault();
  const payload = {
    name: $('coolingName').value.trim(),
    amount: Number($('coolingAmount').value),
    category: $('coolingCategory').value,
    account_id: $('coolingAccount').value || null,
    cooling_days: Number($('coolingDays').value),
    note: $('coolingNote').value.trim(),
  };
  try {
    await api('/api/lab/cooling', { method: 'POST', body: JSON.stringify(payload) });
    closeModal('coolingModal');
    await loadCooling();
  } catch (err) {
    alert(err.message);
  }
}

async function decideCooling(id, decision) {
  if (decision === 'bought' && !confirm('冷静期结束后还是决定买？会立即记一笔支出并联动账户余额。')) return;
  try {
    await api(`/api/lab/cooling/${id}/decide`, {
      method: 'POST', body: JSON.stringify({ decision }),
    });
    if (decision === 'skipped') celebrate();
    await loadCooling();
  } catch (e) {
    alert(e.message);
  }
}

async function deleteCooling(id) {
  if (!confirm('把这个项目从冷静室移除？')) return;
  try {
    await api(`/api/lab/cooling/${id}`, { method: 'DELETE' });
    await loadCooling();
  } catch (e) {
    alert(e.message);
  }
}

/* ---------------- 无支出挑战 ---------------- */
async function loadChallenges() {
  try {
    challengeCache = await api('/api/lab/challenges');
    renderChallenges(challengeCache);
  } catch (e) {
    alert(e.message);
  }
}

function challengeStatusText(status) {
  return { active: '进行中', upcoming: '未开始', finished: '已结束', paused: '已暂停' }[status] || status;
}

function renderChallenges(data) {
  const items = data.items || [];
  $('challengeList').innerHTML = items.length
    ? items.map(challengeCard).join('')
    : '<div class="lab-empty">还没有挑战。<br>试试“7 天不点外卖”或“一周不买购物类东西”。</div>';
}

function challengeCard(item) {
  const badgeClass = item.status === 'active' ? 'is-active' : (item.status === 'finished' ? 'is-done' : '');
  const milestone = item.next_milestone
    ? `距离 ${item.next_milestone} 天还差 ${Math.max(0, item.next_milestone - item.current_streak)} 天`
    : '已经拿满里程碑';
  return `<article class="challenge-card">
    <div class="challenge-top">
      <div><strong>${escapeHtml(item.title)}</strong>
        <div class="challenge-meta">${escapeHtml(item.category_label)} · ${escapeHtml(item.start_date)} ~ ${escapeHtml(item.end_date)}</div>
      </div>
      <span class="challenge-badge ${badgeClass}">${challengeStatusText(item.status)}</span>
    </div>
    <div class="challenge-stats">
      <span>连续 <b>${item.current_streak}</b> 天</span>
      <span>最佳 <b>${item.best_streak}</b> 天</span>
      <span>成功 <b>${item.success_days}</b> / ${item.elapsed_days} 天</span>
      <span>失败 <b>${item.failed_days}</b> 天</span>
    </div>
    <div class="category-bar challenge-bar"><span style="width:${Math.min(100, item.progress || 0)}%"></span></div>
    <div class="challenge-foot">
      <span class="subtle">${escapeHtml(milestone)}</span>
      <div class="challenge-actions">
        <button class="btn btn-ghost lab-small-btn" type="button" onclick="openChallengeForm(${item.id})">编辑</button>
        <button class="btn btn-ghost lab-small-btn" type="button" onclick="toggleChallenge(${item.id})">${item.active ? '暂停' : '继续'}</button>
        <button class="btn btn-ghost lab-small-btn lab-del" type="button" onclick="deleteChallenge(${item.id})">删除</button>
      </div>
    </div>
  </article>`;
}

function openChallengeForm(id = null) {
  const item = id && challengeCache ? challengeCache.items.find(x => x.id === id) : null;
  $('challengeForm').reset();
  $('challengeId').value = item ? item.id : '';
  $('challengeTitle').value = item ? item.title : '';
  fillChallengeCategories();
  $('challengeCategory').value = item ? item.category : '';
  $('challengeStart').value = item ? item.start_date : dateToday();
  $('challengeEnd').value = item ? item.end_date : addDays(dateToday(), 7);
  openModal('challengeModal');
}

async function saveChallenge(e) {
  e.preventDefault();
  const id = $('challengeId').value;
  const payload = {
    title: $('challengeTitle').value.trim(),
    category: $('challengeCategory').value,
    start_date: $('challengeStart').value,
    end_date: $('challengeEnd').value,
    active: 1,
  };
  try {
    await api(id ? `/api/lab/challenges/${id}` : '/api/lab/challenges', {
      method: id ? 'PUT' : 'POST', body: JSON.stringify(payload),
    });
    closeModal('challengeModal');
    await loadChallenges();
  } catch (err) {
    alert(err.message);
  }
}

async function toggleChallenge(id) {
  const item = challengeCache.items.find(x => x.id === id);
  if (!item) return;
  try {
    await api(`/api/lab/challenges/${id}`, {
      method: 'PUT',
      body: JSON.stringify({
        title: item.title, category: item.category, start_date: item.start_date,
        end_date: item.end_date, active: item.active ? 0 : 1,
      }),
    });
    await loadChallenges();
  } catch (e) {
    alert(e.message);
  }
}

async function deleteChallenge(id) {
  if (!confirm('删除这个挑战？')) return;
  try {
    await api(`/api/lab/challenges/${id}`, { method: 'DELETE' });
    await loadChallenges();
  } catch (e) {
    alert(e.message);
  }
}

function addDays(iso, days) {
  const d = new Date(iso + 'T00:00:00');
  d.setDate(d.getDate() + days);
  return d.toISOString().slice(0, 10);
}

/* ---------------- 情绪账本 ---------------- */
async function loadMood() {
  try {
    const month = $('moodMonth').value || currentMonth();
    const [mood, sbti] = await Promise.all([
      api('/api/lab/mood?month=' + encodeURIComponent(month)),
      api('/api/lab/sbti'),
    ]);
    moodCache = mood;
    sbtiCache = sbti;
    renderMood(mood);
    renderSbti(sbti);
  } catch (e) {
    alert(e.message);
  }
}

/* SBTI 人格图鉴：列出全部 27 型，当前这一型高亮 */
async function openSbtiGallery() {
  if (!sbtiCache) {
    try { sbtiCache = await api('/api/lab/sbti'); } catch (e) { alert(e.message); return; }
  }
  const types = sbtiCache.types || [];
  const current = sbtiCache.type || {};
  if (!types.length) return;
  $('sbtiGallery').innerHTML = types.map(t => {
    const isCurrent = t.code === current.code;
    const art = typeof sbtiImg === 'function' ? sbtiImg(t.code, 76, { lazy: true }) : '';
    const rule = t.special === 'fallback'
      ? '所有类型匹配度 < 60% 时兜底'
      : (t.special === 'drink_gate' ? '原版饮酒题触发，账本无法触发'
        : `模式 ${t.pattern}`);
    return `<article class="sbti-card${isCurrent ? ' is-current' : ''}"
        role="button" tabindex="0"
        onclick="openSbtiCard('${escapeHtml(t.code)}')"
        onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();openSbtiCard('${escapeHtml(t.code)}')}">
      <div class="sbti-card-art">${art}</div>
      <div class="sbti-card-head">
        <h4>${escapeHtml(t.name)}</h4>
        <span class="sbti-card-code">${escapeHtml(t.code)}</span>
        ${isCurrent ? '<span class="sbti-badge">当前</span>' : ''}
      </div>
      <p class="sbti-card-tagline">${escapeHtml(t.tagline)}</p>
      <ul class="sbti-card-traits">${(t.traits || []).map(x => `<li>${escapeHtml(x)}</li>`).join('')}</ul>
      <p class="sbti-card-rule">${escapeHtml(t.rarity_label)} ${escapeHtml(t.share)} · ${escapeHtml(rule)}</p>
    </article>`;
  }).join('');
  openModal('sbtiGalleryModal');
}

/* 点图鉴里的卡片：看官方原卡 */
function openSbtiCard(code) {
  const url = typeof sbtiCardUrl === 'function' ? sbtiCardUrl(code) : '';
  if (!url) return;
  $('sbtiCardTitle').textContent = `${sbtiLabel(code)} · ${code}`;
  $('sbtiCardImg').src = url;
  $('sbtiCardImg').alt = `${sbtiLabel(code)}（${code}）官方结果卡`;
  openModal('sbtiCardModal');
}

/* 15 维明细：每个维度都摊开它的推演信号，方便核对 */
function openSbtiDetail() {
  const data = sbtiCache;
  if (!data || !data.dimensions) return;
  const models = data.models || [];
  const dims = data.dimensions || [];
  const type = data.type || {};

  const lead = data.ready
    ? `<div class="sbti-detail-lead">
    当前人格 <b>${escapeHtml(type.name || '')}</b>（${escapeHtml(type.code || '')}）·
    模式 <b>${escapeHtml(data.pattern || '')}</b> ·
    匹配度 <b>${data.similarity}%</b> ·
    与模板距离 <b>${data.distance}</b> / 30 ·
    精确命中 <b>${data.exact}</b> / 15 维
    ${data.fallback ? '<br>没有类型匹配度达到 60%，已按原版规则兜底为「傻乐者」。' : ''}
  </div>`
    : `<div class="sbti-detail-lead">
    支出记录还不够（${data.expense_count || 0} / ${data.need || 5} 笔），先不做人格匹配。<br>
    下面是目前的 15 维推演结果，灰显的维度表示账本里还缺对应信号。
  </div>`;

  const bars = models.map(m => `<div class="sbti-model-row">
      <span class="sbti-model-name">${escapeHtml(m.name)}</span>
      <span class="sbti-model-track"><span class="sbti-model-fill" style="width:${m.score}%"></span></span>
      <span class="sbti-model-score">${m.score}</span>
    </div>`).join('');

  const order = ['S', 'E', 'A', 'Ac', 'So'];
  const grouped = order.map(code => {
    const list = dims.filter(d => d.key.replace(/[0-9]/g, '') === code);
    if (!list.length) return '';
    const m = models.find(x => x.code === code) || { name: code, desc: '' };
    return `<div class="sbti-dim-group">
      <h4>${escapeHtml(m.name)}<span>${escapeHtml(m.desc || '')}</span></h4>
      ${list.map(d => `<div class="sbti-dim${d.enough ? '' : ' is-weak'}">
        <span class="sbti-dim-key">${escapeHtml(d.key)}</span>
        <div class="sbti-dim-main">
          <div class="sbti-dim-name">${escapeHtml(d.name)}<em>${escapeHtml(d.level_desc)}</em></div>
          <div class="sbti-dim-evidence">${escapeHtml(d.evidence)}</div>
        </div>
        <span class="sbti-dim-level is-${d.level}">${escapeHtml(d.level)}</span>
      </div>`).join('')}
    </div>`;
  }).join('');

  const foot = `<div class="sbti-detail-foot">
    规则来自 SBTI 原版：15 维各取 L/M/H，与 25 个标准人格的模式串做曼哈顿距离，
    相似度 = (1 − 距离 / 30) × 100%，最佳匹配 < 60% 时兜底「傻乐者」。
    灰显的维度表示账本数据还不够，暂按中性（M）参与匹配。
  </div>`;

  $('sbtiDetail').innerHTML = lead
    + `<div class="sbti-model">${bars}</div>`
    + grouped + foot;
  openModal('sbtiDetailModal');
}

function renderSbti(data) {
  if (!data) return;

  // 数据不够：明确显示「还没有结论」，不硬套一个人格
  if (!data.ready || !data.type) {
    const have = data.expense_count || 0;
    const need = data.need || 5;
    $('sbtiEmblem').innerHTML = typeof sbtiEmptySvg === 'function' ? sbtiEmptySvg(96) : '';    $('sbtiEmblem').setAttribute('aria-hidden', 'true');
    $('sbtiCode').textContent = 'SBTI';
    const emptyRarity = $('sbtiRarity');
    emptyRarity.textContent = '';
    emptyRarity.className = 'sbti-rarity';
    $('sbtiName').textContent = '还看不出你是哪一型';
    $('sbtiTagline').textContent = '先记几笔账，这里会长出你的人格';
    $('sbtiTraits').innerHTML = '';
    $('sbtiEvidence').textContent = `已有 ${have} 笔支出，还差 ${Math.max(0, need - have)} 笔开始推演`;
    $('sbtiNote').textContent = '';
    return;
  }

  const t = data.type;
  const art = typeof sbtiImg === 'function' ? sbtiImg(t.code, 96) : '';
  if (art) {
    $('sbtiEmblem').innerHTML = art;
  }
  $('sbtiEmblem').setAttribute('aria-hidden', art ? 'true' : 'false');
  $('sbtiCode').textContent = t.code;
  const rarity = $('sbtiRarity');
  rarity.textContent = `${t.rarity_label} · ${t.share}`;
  rarity.className = 'sbti-rarity is-' + String(t.rarity || '').toLowerCase();
  $('sbtiName').textContent = `你是「${t.name}」`;
  $('sbtiTagline').textContent = t.tagline;
  const stateText = { happy: '账本状态不错', calm: '账本状态平静', anxious: '账本状态有点紧' }[t.state] || '';
  $('sbtiTraits').innerHTML = (t.traits || []).map(x => `<span>${escapeHtml(x)}</span>`).join('')
    + (stateText ? `<span class="sbti-state-tag">${escapeHtml(stateText)}</span>` : '');
  const evidence = (data.evidence || []).slice(0, 3).join(' · ');
  $('sbtiEvidence').textContent = evidence
    ? `匹配度 ${data.similarity}%（距离 ${data.distance}/30，命中 ${data.exact}/15 维）· ${evidence}`
    : '';
  $('sbtiNote').textContent = data.note || '';
}

function renderMood(data) {
  $('moodRatio').textContent = `${data.mood_ratio || 0}%`;
  $('moodCountHint').textContent = `${data.mood_count} / ${data.expense_count} 笔支出`;
  $('moodImpulseAmount').textContent = money(data.impulse.amount);
  $('moodImpulseHint').textContent = `占支出 ${data.impulse.percent || 0}% · ${data.impulse.count} 笔`;
  const top = data.top_mood;
  $('moodTop').textContent = top ? `${top.emoji} ${top.label}` : '—';
  $('moodTopHint').textContent = top ? `${money(top.amount)} · ${top.count} 笔` : '还没有足够数据';

  const topDay = [...data.calendar].sort((a, b) => b.expense - a.expense)[0];
  $('moodTopDay').textContent = topDay && topDay.expense > 0 ? topDay.date.slice(5) : '—';
  $('moodTopDayHint').textContent = topDay && topDay.expense > 0 ? `${money(topDay.expense)} · ${topDay.count} 笔` : '—';

  const insight = $('moodInsight');
  if (data.insight && data.insight.text) {
    insight.innerHTML = `<span class="lab-insight-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M9 18h6"/><path d="M10 21h4"/><path d="M12 3a6 6 0 0 0-3.6 10.8c.6.5.9 1.2.9 1.9V16h5.4v-.3c0-.7.3-1.4.9-1.9A6 6 0 0 0 12 3z"/></svg></span><span>${escapeHtml(data.insight.text)}</span>`;
    insight.classList.remove('hidden');
  } else {
    insight.classList.add('hidden');
    insight.innerHTML = '';
  }

  const moods = data.moods.filter(m => m.count > 0);
  const maxMood = Math.max(1, ...moods.map(m => m.amount));
  $('moodList').innerHTML = moods.length
    ? moods.map(m => `<div>
        <div class="category-row">
          <span class="category-label">${m.emoji} ${escapeHtml(m.label)}</span>
          <span class="category-value">${money(m.amount)} <small class="subtle">${m.count} 笔 · 均 ${money(m.avg)}</small></span>
        </div>
        <div class="category-bar"><span style="width:${Math.max(2, m.amount / maxMood * 100)}%"></span></div>
      </div>`).join('')
    : '<div class="lab-empty">这个月还没有心情记录。<br>下次记账时选一个 emoji，月底就能看到心情和花钱的关系。</div>';

  const imp = data.impulse;
  $('impulsePanel').innerHTML = imp.count
    ? `<div class="impulse-big">${money(imp.amount)}</div>
       <div class="impulse-line"><span>占本月支出</span><b>${imp.percent}%</b></div>
       <div class="impulse-line"><span>冲动消费笔数</span><b>${imp.count} 笔</b></div>
       <div class="impulse-line"><span>最容易冲动的分类</span><b>${escapeHtml(imp.top_category || '—')}</b></div>
       <p class="lab-tip">小提示：勾选“冲动消费”不需要自责，它只是帮你看见模式。</p>`
    : `<div class="lab-empty">这个月没有标记过冲动消费。<br>记账时勾一下“冲动消费”，这里就会开始有数据。</div>`;

  renderMoodCalendar(data);
}

function renderMoodCalendar(data) {
  const [year, month] = ($('moodMonth').value || currentMonth()).split('-').map(Number);
  const days = new Date(year, month, 0).getDate();
  const first = new Date(year, month - 1, 1).getDay();
  const offset = (first + 6) % 7;
  const byDate = new Map(data.calendar.map(c => [c.date, c]));
  const maxExpense = Math.max(1, ...data.calendar.map(c => c.expense));
  const week = ['一', '二', '三', '四', '五', '六', '日'];
  const cells = week.map(w => `<div class="mood-weekday">${w}</div>`);
  for (let i = 0; i < offset; i++) cells.push('<div class="mood-day is-blank"></div>');
  for (let day = 1; day <= days; day++) {
    const date = `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
    const cell = byDate.get(date);
    const level = cell ? Math.max(1, Math.ceil(cell.expense / maxExpense * 4)) : 0;
    const title = cell ? `${date} · 支出 ${money(cell.expense)} · ${cell.count} 笔${cell.label ? ' · ' + cell.label : ''}` : date;
    cells.push(`<div class="mood-day level-${level} ${cell ? '' : 'is-empty'}" title="${escapeHtml(title)}">
      <span class="mood-day-num">${day}</span>
      <span class="mood-day-emoji">${cell && cell.emoji ? cell.emoji : ''}</span>
    </div>`);
  }
  $('moodCalendar').innerHTML = cells.join('');
}

/* ---------------- 平行人生 ---------------- */
async function loadParallel() {
  try {
    parallelCache = await api('/api/lab/parallel');
    parallelLoaded = true;
    const select = $('parallelCategory');
    const all = `<option value="all">全部支出（月均 ${money(parallelCache.total_avg)}）</option>`;
    select.innerHTML = all + parallelCache.categories
      .map(c => `<option value="${escapeHtml(c.category)}">${escapeHtml(c.category)}（月均 ${money(c.avg)}）</option>`)
      .join('');
    $('parallelRange').textContent = parallelCache.months_used
      ? `基于 ${parallelCache.months_used} 个有账单的月份：${parallelCache.range_label}`
      : '还没有足够的账单数据';
    renderParallel();
  } catch (e) {
    alert(e.message);
  }
}

function parallelValues() {
  return {
    category: $('parallelCategory').value,
    reduce: Number($('parallelReduce').value),
    rate: Number($('parallelReturn').value),
    years: Number($('parallelYears').value),
  };
}

function parallelBase(v) {
  if (!parallelCache || !parallelCache.months_used) return 0;
  if (v.category === 'all') return parallelCache.total_avg;
  const found = parallelCache.categories.find(c => c.category === v.category);
  return found ? found.avg : 0;
}

function parallelCalc(v, base) {
  const monthly = base * v.reduce / 100;
  const months = v.years * 12;
  const monthlyRate = v.rate / 100 / 12;
  const principal = monthly * months;
  const future = monthlyRate > 0
    ? monthly * (Math.pow(1 + monthlyRate, months) - 1) / monthlyRate
    : principal;
  return { monthly, months, principal, future, gain: future - principal };
}

function renderParallel() {
  const v = parallelValues();
  $('parallelReduceValue').textContent = `${v.reduce}%`;
  $('parallelReturnValue').textContent = `${v.rate}%`;
  $('parallelYearsValue').textContent = `${v.years} 年`;

  const base = parallelBase(v);
  const calc = parallelCalc(v, base);
  const label = v.category === 'all' ? '全部支出' : `${v.category}支出`;
  $('parallelMonthly').textContent = money(calc.monthly);
  $('parallelMonthlyHint').textContent = base > 0 ? `${label}月均 ${money(base)} 的 ${v.reduce}%` : '先记几笔账再来做实验';
  $('parallelFuture').textContent = money(calc.future);
  $('parallelFutureHint').textContent = `${v.years} 年后`;
  $('parallelPrincipal').textContent = money(calc.principal);
  $('parallelGain').textContent = money(calc.gain);

  if (!base) {
    $('parallelStory').textContent = '还没有足够的账单数据。先在「账单」里记几笔，这个实验才有意义。';
  } else {
    const monthsOfSpend = calc.future / base;
    $('parallelStory').innerHTML =
      `如果每月少花 <b>${money(calc.monthly)}</b>（${escapeHtml(label)}的 ${v.reduce}%），` +
      `按年化 <b>${v.rate}%</b> 计算，<b>${v.years} 年</b>后大约是 <b>${money(calc.future)}</b>；` +
      `其中本金 ${money(calc.principal)}，收益 ${money(calc.gain)}。` +
      `这相当于 ${monthsOfSpend.toFixed(1)} 个月的${escapeHtml(label)}。`;
  }
  renderParallelChart();
}

function renderParallelChart() {
  const canvas = $('parallelChart');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const w = canvas.clientWidth || 720;
  const h = 300;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  canvas.style.height = h + 'px';
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const v = parallelValues();
  const base = parallelBase(v);
  if (!base) {
    ctx.fillStyle = '#6F6862';
    ctx.font = '12px -apple-system,"Microsoft YaHei",sans-serif';
    ctx.fillText('还没有数据可以模拟', 8, 28);
    return;
  }
  const calc = parallelCalc(v, base);
  const pad = { l: 54, r: 12, t: 18, b: 28 };
  const plotW = w - pad.l - pad.r;
  const plotH = h - pad.t - pad.b;
  const max = Math.max(1, calc.future);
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
    ctx.fillText(shortMoney(max * (4 - i) / 4), 4, y + 3);
  }

  const years = v.years;
  const step = plotW / years;
  const barW = Math.max(3, Math.min(22, step * 0.55));
  const monthly = calc.monthly;
  const r = v.rate / 100 / 12;
  for (let year = 1; year <= years; year++) {
    const months = year * 12;
    const principal = monthly * months;
    const total = r > 0 ? monthly * (Math.pow(1 + r, months) - 1) / r : principal;
    const gain = total - principal;
    const x = pad.l + (year - 1) * step + step / 2 - barW / 2;
    const baseY = pad.t + plotH;
    const hPrincipal = principal / max * plotH;
    const hGain = gain / max * plotH;
    ctx.fillStyle = '#B73F42';
    ctx.fillRect(x, baseY - hPrincipal, barW, hPrincipal);
    ctx.fillStyle = 'rgba(85,122,87,.45)';
    ctx.fillRect(x, baseY - hPrincipal - hGain, barW, hGain);
    if (years <= 12 || year % Math.ceil(years / 10) === 0 || year === years) {
      ctx.fillStyle = '#6F6862';
      ctx.fillText(String(year), x + barW / 2 - 3, h - 8);
    }
  }
  ctx.fillStyle = '#6F6862';
  ctx.font = '10px -apple-system,"Microsoft YaHei",sans-serif';
}

function shortMoney(n) {
  if (n >= 10000) return (n / 10000).toFixed(0) + '万';
  if (n >= 1000) return (n / 1000).toFixed(0) + 'k';
  return Math.round(n);
}

function randomParallel() {
  const options = Array.from($('parallelCategory').options).map(o => o.value);
  const pick = arr => arr[Math.floor(Math.random() * arr.length)];
  $('parallelCategory').value = pick(options);
  $('parallelReduce').value = pick([10, 20, 30, 40]);
  $('parallelReturn').value = pick([3, 5, 7, 10]);
  $('parallelYears').value = pick([3, 5, 10, 20]);
  renderParallel();
}

/* ---------------- 时间胶囊 ---------------- */
async function loadCapsules() {
  try {
    capsuleCache = await api('/api/lab/capsules');
    renderCapsules(capsuleCache);
  } catch (e) {
    alert(e.message);
  }
}

function renderCapsules(data) {
  const items = data.items || [];
  $('capsuleList').innerHTML = items.length
    ? items.map(capsuleCard).join('')
    : '<div class="lab-empty">还没有时间胶囊。<br>写一封给一年后的自己，到期再回来看看。</div>';
}

function capsuleCard(item) {
  const opened = !!item.opened_at;
  const ready = item.ready;
  const cls = opened ? 'is-opened' : (ready ? 'is-ready' : 'is-locked');
  const icon = opened ? '📬' : (ready ? '✉️' : '🔒');
  const meta = opened
    ? `已于 ${escapeHtml(item.opened_at)} 打开`
    : (ready ? '已经可以打开了' : `还有 ${item.days_left} 天`);
  const preview = opened ? item.message : (item.message.length > 72 ? item.message.slice(0, 72) + '…' : item.message);
  const action = ready || opened
    ? `<button class="btn btn-primary" type="button" onclick="viewCapsule(${item.id})">${opened ? '再看一次' : '打开'}</button>`
    : '';
  return `<article class="capsule-card ${cls}">
    <div class="capsule-icon">${icon}</div>
    <div class="capsule-body">
      <div class="capsule-top"><strong>${escapeHtml(item.title)}</strong></div>
      <div class="capsule-preview">${escapeHtml(preview)}</div>
      <div class="capsule-dates">${meta} · 写给 ${escapeHtml(item.target_date)}${item.target_amount > 0 ? ` · 目标 ${money(item.target_amount)}` : ''}</div>
    </div>
    <div class="capsule-actions">${action}
      <button class="btn btn-ghost lab-small-btn lab-del" type="button" onclick="deleteCapsule(${item.id})">删除</button>
    </div>
  </article>`;
}

function openCapsuleForm() {
  $('capsuleForm').reset();
  $('capsuleTarget').value = addDays(dateToday(), 365);
  openModal('capsuleModal');
  setTimeout(() => $('capsuleTitle').focus(), 30);
}

async function saveCapsule(e) {
  e.preventDefault();
  const payload = {
    title: $('capsuleTitle').value.trim(),
    message: $('capsuleMessage').value.trim(),
    target_date: $('capsuleTarget').value,
    target_amount: Number($('capsuleAmount').value || 0),
  };
  try {
    await api('/api/lab/capsules', { method: 'POST', body: JSON.stringify(payload) });
    closeModal('capsuleModal');
    await loadCapsules();
  } catch (err) {
    alert(err.message);
  }
}

async function viewCapsule(id) {
  try {
    const data = await api(`/api/lab/capsules/${id}/open`, { method: 'POST' });
    const item = data.item;
    const c = data.comparison;
    $('capsuleViewTitle').textContent = item.title;
    const targetBlock = c.target_amount > 0
      ? `<div class="capsule-compare-row"><span>当时的目标</span><b>${money(c.target_amount)}</b></div>
         <div class="capsule-compare-row"><span>现在净资产</span><b>${money(c.net_assets)}</b></div>
         <div class="capsule-compare-row"><span>${c.target_reached ? '已经达成' : '还差'}</span><b class="${c.target_reached ? 'green' : ''}">${money(Math.abs(c.target_delta))}</b></div>`
      : `<div class="capsule-compare-row"><span>现在净资产</span><b>${money(c.net_assets)}</b></div>`;
    $('capsuleViewBody').innerHTML = `
      <div class="capsule-letter">${escapeHtml(item.message).replace(/\n/g, '<br>')}</div>
      <div class="capsule-compare">
        <div class="capsule-compare-title">这 ${c.days_elapsed} 天里</div>
        ${targetBlock}
        <div class="capsule-compare-row"><span>期间总支出</span><b>${money(c.spent_since)}</b></div>
        <div class="capsule-compare-row"><span>账户资产 / 信用卡欠款</span><b>${money(c.assets)} / ${money(c.liabilities)}</b></div>
      </div>`;
    openModal('capsuleViewModal');
    await loadCapsules();
  } catch (e) {
    alert(e.message);
  }
}

async function deleteCapsule(id) {
  if (!confirm('删除这个时间胶囊？')) return;
  try {
    await api(`/api/lab/capsules/${id}`, { method: 'DELETE' });
    await loadCapsules();
  } catch (e) {
    alert(e.message);
  }
}

/* ---------------- 小彩蛋 ---------------- */
function celebrate() {
  if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const canvas = $('confettiCanvas');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const w = window.innerWidth;
  const h = window.innerHeight;
  canvas.width = w;
  canvas.height = h;
  const colors = ['#B73F42', '#557A57', '#B8862F', '#436C85', '#909399'];
  const parts = Array.from({ length: 70 }, () => ({
    x: w / 2 + (Math.random() - 0.5) * 160,
    y: h * 0.35,
    vx: (Math.random() - 0.5) * 9,
    vy: -Math.random() * 10 - 3,
    size: 4 + Math.random() * 5,
    color: colors[Math.floor(Math.random() * colors.length)],
    rot: Math.random() * Math.PI,
    vr: (Math.random() - 0.5) * 0.3,
    life: 0,
  }));
  const start = performance.now();
  function frame(now) {
    const t = now - start;
    ctx.clearRect(0, 0, w, h);
    parts.forEach(p => {
      p.vy += 0.35;
      p.x += p.vx;
      p.y += p.vy;
      p.rot += p.vr;
      ctx.save();
      ctx.translate(p.x, p.y);
      ctx.rotate(p.rot);
      ctx.globalAlpha = Math.max(0, 1 - t / 1100);
      ctx.fillStyle = p.color;
      ctx.fillRect(-p.size / 2, -p.size / 2, p.size, p.size * 0.6);
      ctx.restore();
    });
    if (t < 1100) requestAnimationFrame(frame);
    else ctx.clearRect(0, 0, w, h);
  }
  requestAnimationFrame(frame);
}
