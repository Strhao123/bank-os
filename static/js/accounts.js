let accountCache=[];
async function initAccounts(){await refreshAccounts();document.getElementById('accountForm').addEventListener('submit',saveAccount);document.getElementById('adjustForm').addEventListener('submit',saveAdjustment);document.getElementById('cardType').addEventListener('change',accountTypeToggle);}
async function refreshAccounts(){accountCache=await api('/api/accounts');renderAccounts()}
let activeAccountFilter = 'all';

function renderAccounts(){
  const host=document.getElementById('accountsList');
  const filters=document.getElementById('accountFilters');
  const summary=document.getElementById('accountSummary');

  const count=(fn)=>accountCache.filter(fn).length;
  document.getElementById('countAll').textContent=accountCache.length;
  document.getElementById('countDebit').textContent=count(a=>a.card_type==='debit');
  document.getElementById('countCredit').textContent=count(a=>a.card_type==='credit');
  document.getElementById('countClass1').textContent=count(a=>a.card_type==='debit' && a.debit_class==='I类卡');
  document.getElementById('countClass2').textContent=count(a=>a.card_type==='debit' && a.debit_class==='II类卡');
  document.getElementById('countClass3').textContent=count(a=>a.card_type==='debit' && a.debit_class==='III类卡');

  if(filters && !filters.dataset.bound){
    filters.addEventListener('click',e=>{
      const btn=e.target.closest('[data-filter]');
      if(!btn)return;
      activeAccountFilter=btn.dataset.filter;
      filters.querySelectorAll('.account-filter').forEach(x=>x.classList.toggle('active',x===btn));
      renderAccounts();
    });
    filters.dataset.bound='1';
  }

  let filtered=accountCache.filter(a=>{
    if(activeAccountFilter==='all')return true;
    if(activeAccountFilter==='debit' || activeAccountFilter==='credit')return a.card_type===activeAccountFilter;
    return a.card_type==='debit' && (a.debit_class||'I类卡')===activeAccountFilter;
  });

  summary.textContent=`当前显示 ${filtered.length} 张银行卡 · 按所属银行分组`;
  if(!accountCache.length){
    host.innerHTML='<div class="panel empty-state">尚未添加账户，点击右上角添加你的银行卡。</div>';
    return;
  }
  if(!filtered.length){
    host.innerHTML='<div class="panel empty-state">这个分类下暂无银行卡。</div>';
    return;
  }

  const groups=new Map();
  filtered.forEach(a=>{
    const bank=(a.bank||'未填写银行').trim()||'未填写银行';
    if(!groups.has(bank))groups.set(bank,[]);
    groups.get(bank).push(a);
  });

  host.innerHTML=Array.from(groups.entries()).map(([bank,accounts])=>`
    <section class="account-bank-group">
      <div class="account-bank-heading">
        <div><strong>${escapeHtml(bank)}</strong><span>${accounts.length} 张银行卡</span></div>
      </div>
      <div class="account-grid">${accounts.map(a=>{
        const credit=a.card_type==='credit';
        const main=credit?Number(a.credit_used):Number(a.balance);
        const inactive=!a.active;
        return `<div class="account-card ${inactive?'inactive':''}">
          <div class="account-card-head"><div>
            <div class="bank-name">${escapeHtml(a.bank)}</div>
            <div class="card-name">${escapeHtml(a.card_name)}</div>
            <div class="card-number">${a.card_number?('•••• •••• •••• '+escapeHtml(a.card_number.slice(-4))):'未录入卡号'}</div>
          </div><span class="account-type-tag ${credit?'credit':''}">${credit?'信用卡':escapeHtml(a.debit_class||'借记卡')}</span></div>
          <div class="account-balance">${money(main)}</div>
          <div class="account-extra">${credit?`额度 ${money(a.credit_limit)} · 可用 ${money(Math.max(0,a.credit_limit-a.credit_used))}`:`余额管理：${a.balance_mode==='auto'?'自动':'手动'}`}<br>用途：${escapeHtml(a.purpose||'未填写')}<br>状态：${a.active?'启用':'停用'}</div>
          <div class="account-actions"><button class="btn btn-secondary" onclick="editAccount(${a.id})">编辑</button><button class="btn btn-secondary" onclick="openAdjustment(${a.id})">余额校准</button><button class="btn btn-secondary" onclick="toggleAccount(${a.id})">${a.active?'停用':'启用'}</button><button class="btn btn-danger" onclick="removeAccount(${a.id})">删除</button></div>
        </div>`;
      }).join('')}</div>
    </section>`).join('');
}
function accountTypeToggle(){const credit=document.getElementById('cardType').value==='credit';document.getElementById('debitClassWrap').classList.toggle('hidden',credit);document.getElementById('balanceWrap').classList.toggle('hidden',credit);document.getElementById('creditLimitWrap').classList.toggle('hidden',!credit);document.getElementById('creditUsedWrap').classList.toggle('hidden',!credit)}
function openAccountForm(a=null){document.getElementById('accountForm').reset();document.getElementById('accountId').value=a?.id||'';document.getElementById('accountModalTitle').textContent=a?'编辑账户':'添加账户';document.getElementById('bankName').value=a?.bank||'';document.getElementById('cardName').value=a?.card_name||'';document.getElementById('cardNumber').value=a?.card_number||'';document.getElementById('cardType').value=a?.card_type||'debit';document.getElementById('debitClass').value=a?.debit_class||'I类卡';document.getElementById('balanceMode').value=a?.balance_mode||'auto';document.getElementById('balance').value=a?.balance||0;document.getElementById('creditLimit').value=a?.credit_limit||0;document.getElementById('creditUsed').value=a?.credit_used||0;document.getElementById('purpose').value=a?.purpose||'';document.getElementById('accountActive').checked=a?!!a.active:true;accountTypeToggle();openModal('accountModal')}
function editAccount(id){openAccountForm(accountCache.find(a=>a.id===id))}
async function saveAccount(e){e.preventDefault();const id=document.getElementById('accountId').value;const d={bank:bankName.value,card_name:cardName.value,card_number:cardNumber.value.replace(/\s+/g,''),card_type:cardType.value,debit_class:debitClass.value,balance_mode:balanceMode.value,balance:Number(balance.value||0),credit_limit:Number(creditLimit.value||0),credit_used:Number(creditUsed.value||0),purpose:purpose.value,active:accountActive.checked?1:0};try{await api(id?`/api/accounts/${id}`:'/api/accounts',{method:id?'PUT':'POST',body:JSON.stringify(d)});closeModal('accountModal');await refreshAccounts()}catch(err){alert(err.message)}}
async function toggleAccount(id){const a=accountCache.find(x=>x.id===id);try{await api(`/api/accounts/${id}`,{method:'PUT',body:JSON.stringify({...a,active:a.active?0:1})});await refreshAccounts()}catch(e){alert(e.message)}}
async function removeAccount(id){if(!confirm('确认删除此账户？若账户有历史记录将无法删除，请停用。'))return;try{await api(`/api/accounts/${id}`,{method:'DELETE'});await refreshAccounts()}catch(e){alert(e.message)}}
function openAdjustment(id){const a=accountCache.find(x=>x.id===id);document.getElementById('adjustId').value=id;const credit=a.card_type==='credit';document.getElementById('adjustFields').innerHTML=credit?`<label>当前信用卡欠款<input id="adjustCreditUsed" type="number" step="0.01" value="${a.credit_used}"></label>`:`<label>当前账户余额<input id="adjustBalance" type="number" step="0.01" value="${a.balance}"></label>`;openModal('adjustModal')}
async function saveAdjustment(e){e.preventDefault();const id=adjustId.value;const a=accountCache.find(x=>x.id==id);const body=a.card_type==='credit'?{credit_used:Number(adjustCreditUsed.value)}:{balance:Number(adjustBalance.value)};try{await api(`/api/accounts/${id}/adjust`,{method:'POST',body:JSON.stringify(body)});closeModal('adjustModal');await refreshAccounts()}catch(e){alert(e.message)}}
