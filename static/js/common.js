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
function closeModal(id){document.getElementById(id)?.classList.remove('open')}
function openModal(id){document.getElementById(id)?.classList.add('open')}
function dateToday(){return new Date().toISOString().slice(0,10)}
function currentMonth(){return new Date().toISOString().slice(0,7)}
function escapeHtml(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
