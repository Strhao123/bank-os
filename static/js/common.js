const money = n => '¥' + Number(n||0).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
async function api(url, options={}){const opts={...options,headers:{'Content-Type':'application/json',...(options.headers||{})}};const res=await fetch(url,opts);let data;try{data=await res.json()}catch{data={}}if(!res.ok)throw new Error(data.error||`请求失败 (${res.status})`);return data}
function closeModal(id){document.getElementById(id)?.classList.remove('open')}
function openModal(id){document.getElementById(id)?.classList.add('open')}
function dateToday(){return new Date().toISOString().slice(0,10)}
function currentMonth(){return new Date().toISOString().slice(0,7)}
function escapeHtml(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
