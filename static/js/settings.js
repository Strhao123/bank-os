let pwaInstallPrompt = null;

function initSettings() {
  const form = document.getElementById('restoreForm');
  if (form) form.addEventListener('submit', restoreData);
  initPwaInstall();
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
