const money = n => '¥' + Number(n||0).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
function loginUrl(){return '/login?next=' + encodeURIComponent(location.pathname + location.search)}
async function api(url, options={}){const opts={...options,headers:{'Content-Type':'application/json',...(options.headers||{})}};const res=await fetch(url,opts);if(res.status===401){location.href=loginUrl();throw new Error('登录状态已失效，请重新输入密码')}let data;try{data=await res.json()}catch{data={}}if(!res.ok)throw new Error(data.error||`请求失败 (${res.status})`);return data}
async function lockSite(){
  try{
    const res=await fetch('/api/lock',{method:'POST',headers:{'Content-Type':'application/json'}});
    if(!res.ok && res.status!==401) throw new Error('锁定失败');
  }catch(e){
    alert('锁定失败，请重试');
    return;
  }
  location.href='/login';
}
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  });
}
/* 操作列图标：线性描边，颜色由 .icon-btn 的 currentColor 决定 */
const ACT_ICON = {
  edit: '<svg viewBox="0 0 24 24"><path d="M4 20h4L19 9a2.8 2.8 0 0 0-4-4L4 16v4z"/><path d="M13.5 6.5l4 4"/></svg>',
  del: '<svg viewBox="0 0 24 24"><path d="M4 7h16"/><path d="M9.5 7V4.8h5V7"/><path d="M6.5 7l1 13h9l1-13"/><path d="M10 11v5.5M14 11v5.5"/></svg>',
};

function closeModal(id){document.getElementById(id)?.classList.remove('open')}
function openModal(id){document.getElementById(id)?.classList.add('open')}
function dateToday(){return new Date().toISOString().slice(0,10)}
function currentMonth(){return new Date().toISOString().slice(0,7)}
function escapeHtml(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}

/* 轻量 toast：给「排序被取消」这类瞬时反馈一个可见出口 */
let toastSeq = 0;
function toast(message, kind = 'info', ms = 2200) {
  if (!message) return;
  let host = document.getElementById('toastHost');
  if (!host) {
    host = document.createElement('div');
    host.id = 'toastHost';
    host.className = 'toast-host';
    host.setAttribute('aria-live', 'polite');
    document.body.appendChild(host);
  }
  const node = document.createElement('div');
  node.className = 'toast' + (kind === 'warn' ? ' is-warn' : kind === 'error' ? ' is-error' : '');
  node.dataset.seq = String(++toastSeq);
  node.textContent = message;
  host.appendChild(node);
  announce(message);
  setTimeout(() => {
    node.style.opacity = '0';
    node.style.transition = 'opacity .2s ease';
    setTimeout(() => node.remove(), 220);
  }, ms);
  return node;
}

/* 读屏播报：视觉隐藏但辅助技术可读 */
function announce(message) {
  const live = document.getElementById('srLive');
  if (!live) return;
  live.textContent = '';
  setTimeout(() => { live.textContent = String(message || ''); }, 40);
}
