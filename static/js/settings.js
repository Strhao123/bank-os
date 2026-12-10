let pwaInstallPrompt = null;
let modelConfig = null;

function initSettings() {
  const form = document.getElementById('restoreForm');
  if (form) form.addEventListener('submit', restoreData);
  initPwaInstall();
  initModelConfig();
}

function setRestoreStatus(text, type) {
  const box = document.getElementById('restoreStatus');
  box.classList.remove('hidden', 'ok', 'err', 'busy');
  if (!text) {
    box.classList.add('hidden');
    box.textContent = '';
    return;
  }
  box.classList.add(type || 'busy');
  box.textContent = text;
}

async function restoreData(e) {
  e.preventDefault();
  const file = document.getElementById('restoreFile').files[0];
  const password = document.getElementById('restorePassword').value;
  if (!file) {
    setRestoreStatus('请选择备份 zip 文件', 'err');
    return;
  }
  if (!confirm('恢复会覆盖当前账本数据。恢复前会自动备份当前数据库，确定继续？')) return;
  const form = new FormData();
  form.append('file', file);
  form.append('password', password);
  setRestoreStatus('正在校验并恢复数据，请稍候…', 'busy');
  try {
    const res = await fetch('/api/restore', { method: 'POST', body: form });
    if (res.status === 401) {
      location.href = '/login?next=' + encodeURIComponent(location.pathname);
      return;
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `恢复失败（${res.status}）`);
    setRestoreStatus(`恢复成功。${data.backup ? '原数据库已备份为 ' + data.backup + '。' : ''} 页面即将刷新。`, 'ok');
    setTimeout(() => location.reload(), 1600);
  } catch (err) {
    setRestoreStatus(err.message, 'err');
  }
}

/* ---------------- AI 模型配置 ---------------- */

function setModelMessage(text, type) {
  const box = document.getElementById('modelMessage');
  box.classList.remove('hidden', 'ok', 'err', 'busy');
  if (!text) {
    box.classList.add('hidden');
    box.textContent = '';
    return;
  }
  box.classList.add(type || 'busy');
  box.textContent = text;
}

function setModelBadge(text, type) {
  const badge = document.getElementById('modelBadge');
  badge.className = 'model-badge' + (type ? ' ' + type : '');
  badge.textContent = text;
}

/* 已保存的密钥在框内回显掩码，点“修改”才切到可编辑状态 */
let keyEditing = false;

function syncModelKeyField(editing = keyEditing) {
  const input = document.getElementById('modelApiKey');
  const btn = document.getElementById('modelKeyEdit');
  const cfg = modelConfig || {};
  const has = !!cfg.has_key;
  keyEditing = !!(has && editing);

  btn.classList.toggle('hidden', !has);
  btn.textContent = keyEditing ? '取消' : '修改';
  input.readOnly = has && !keyEditing;
  input.type = keyEditing || !has ? 'password' : 'text';
  input.classList.toggle('is-masked', has && !keyEditing);

  if (keyEditing) {
    input.value = '';
    input.placeholder = '输入新的 API Key，留空保存则保持原密钥';
  } else {
    input.value = has ? (cfg.api_key_masked || '••••••') : '';
    input.placeholder = '填写云端 API Key';
  }
}

function applyModelConfig(cfg) {
  modelConfig = cfg;
  document.getElementById('modelBaseUrl').value = cfg.base_url || '';
  document.getElementById('modelName').value = cfg.model || '';
  document.getElementById('modelTemperature').value = cfg.temperature ?? 0.3;
  document.getElementById('modelTimeout').value = cfg.timeout ?? 180;
  syncModelKeyField(false);
}

function modelFormPayload(extra = {}) {
  const payload = {
    base_url: document.getElementById('modelBaseUrl').value.trim(),
    model: document.getElementById('modelName').value.trim(),
    temperature: Number(document.getElementById('modelTemperature').value),
    timeout: Number(document.getElementById('modelTimeout').value),
  };
  const key = document.getElementById('modelApiKey').value.trim();
  const hasSaved = !!(modelConfig && modelConfig.has_key);
  // 掩码值绝不回传：只有没存过密钥，或用户点了“修改”并输入了新值时才发送
  if (!hasSaved || keyEditing) {
    if (key) payload.api_key = key;
  }
  return Object.assign(payload, extra);
}

async function initModelConfig() {
  document.getElementById('modelKeyEdit').addEventListener('click', () => {
    syncModelKeyField(!keyEditing);
    if (keyEditing) document.getElementById('modelApiKey').focus();
  });
  document.getElementById('modelTest').addEventListener('click', testModelConnection);
  document.getElementById('modelSave').addEventListener('click', saveModelConfig);
  document.getElementById('modelClearKey').addEventListener('click', clearModelKey);
  try {
    const cfg = await api('/api/model/config');
    applyModelConfig(cfg);
  } catch (e) {
    setModelMessage('读取模型配置失败：' + e.message, 'err');
  }
  await refreshModelStatus();
}

async function refreshModelStatus() {
  setModelBadge('检测中…');
  try {
    const status = await api('/api/model/status');
    if (status.ok) {
      setModelBadge('已连接', 'ok');
      setModelMessage(`当前云端模型 ${status.model}${status.model_ready ? '' : '（模型名未出现在服务端列表中，请检查模型名）'}。`, 'ok');
    } else {
      setModelBadge('未连接', 'err');
      setModelMessage(status.error || '模型服务未连接，请检查地址后点“测试连接”。', 'err');
    }
  } catch (e) {
    setModelBadge('未知', 'err');
    setModelMessage('无法获取模型状态：' + e.message, 'err');
  }
}

async function testModelConnection() {
  const btn = document.getElementById('modelTest');
  btn.disabled = true;
  setModelMessage('正在测试连接…', 'busy');
  try {
    const res = await fetch('/api/model/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(modelFormPayload()),
    });
    if (res.status === 401) {
      location.href = loginUrl();
      return;
    }
    const data = await res.json().catch(() => ({}));
    if (data.ok) {
      const models = (data.models || []).slice(0, 6).join('、');
      setModelMessage(`连接成功，延迟 ${data.latency_ms} ms${models ? '；可用模型：' + models : ''}`
        + (data.model_ready === false ? `；但列表里没有 ${data.model}` : ''), 'ok');
      setModelBadge('已连接', 'ok');
    } else {
      setModelMessage(data.message || data.error || '连接失败', 'err');
      setModelBadge('未连接', 'err');
    }
  } catch (e) {
    setModelMessage('测试失败：' + e.message, 'err');
  } finally {
    btn.disabled = false;
  }
}

async function saveModelConfig() {
  const btn = document.getElementById('modelSave');
  btn.disabled = true;
  setModelMessage('正在保存…', 'busy');
  try {
    const res = await fetch('/api/model/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(modelFormPayload()),
    });
    if (res.status === 401) {
      location.href = loginUrl();
      return;
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `保存失败（${res.status}）`);
    applyModelConfig(data.config || modelConfig);
    setModelMessage('已保存，下一次生成会立即使用新配置。', 'ok');
    await refreshModelStatus();
  } catch (e) {
    setModelMessage(e.message, 'err');
  } finally {
    btn.disabled = false;
  }
}

async function clearModelKey() {
  if (!confirm('清除已保存的 API Key？清除后报告与管家将无法生成，直到重新填写。')) return;
  try {
    const res = await fetch('/api/model/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(modelFormPayload({ api_key: '', clear_key: true })),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || '清除失败');
    applyModelConfig(data.config || modelConfig);
    setModelMessage('密钥已清除。', 'ok');
  } catch (e) {
    setModelMessage(e.message, 'err');
  }
}

function initPwaInstall() {
  const btn = document.getElementById('installPwa');
  if (!btn) return;
  btn.textContent = '当前浏览器暂不支持安装';
  btn.disabled = true;
  if (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches) {
    btn.textContent = '已在独立窗口中运行';
    btn.disabled = true;
    return;
  }
  window.addEventListener('beforeinstallprompt', e => {
    e.preventDefault();
    pwaInstallPrompt = e;
    btn.textContent = '安装到桌面';
    btn.disabled = false;
  });
  btn.addEventListener('click', async () => {
    if (!pwaInstallPrompt) return;
    pwaInstallPrompt.prompt();
    try {
      const choice = await pwaInstallPrompt.userChoice;
      if (choice && choice.outcome === 'accepted') {
        btn.textContent = '正在安装…';
      }
    } catch (err) {
      setRestoreStatus('安装失败：' + err.message, 'err');
    }
    pwaInstallPrompt = null;
  });
}
