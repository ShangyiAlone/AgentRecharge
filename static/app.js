'use strict';
const {t,html}=window.I18N;
const $=(s,r=document)=>r.querySelector(s);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ADMIN=document.body.dataset.admin==='true';
const money=v=>new Intl.NumberFormat(I18N.locale,{style:'currency',currency:'CNY'}).format((v||0)/100);
const date=v=>new Date(v).toLocaleString(I18N.locale+'-u-ca-gregory',{hour12:false});
const labelKeys={active:'未使用',redeemed:'已兑换',revoked:'已作废',queued:'待处理',processing:'处理中',succeeded:'充值完成',refund_pending:'待退款',refunded:'已退款',closed:'已关闭'};
const labels=new Proxy(labelKeys,{get:(obj,key)=>t(obj[key]||key)});
const badge=s=>html`<span class="badge ${esc(s)}">${esc(labels[s]||s)}</span>`;
const section=new URLSearchParams(location.search).get('section');
const state={csrf:'',operator:null,support:'',card:null,order:null,preview:null,requestKey:null,dashboard:null,tab:['overview','cards'].includes(section)?section:'orders',page:1,cardsPage:1,filter:'',detail:null,addresses:{},geoips:{},selectedOrders:new Map()};
const MAX_SELECTED_ORDERS=200;
let polling=null,visibleCode=false;
async function api(path,body){
 const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),20000);
 try{
  const res=await fetch('/api/'+path,{method:body===undefined?'GET':'POST',credentials:'same-origin',cache:'no-store',headers:body===undefined?{}:{'Content-Type':'application/json','X-CSRFToken':state.csrf},body:body===undefined?undefined:JSON.stringify(body),signal:controller.signal});
  const data=await res.json().catch(()=>({error:t('服务暂时不可用，请稍后重试。')}));
  if(!res.ok){if(res.status===401&&ADMIN&&path!=='admin/login'){state.operator=null;state.dashboard=null;state.detail=null;renderAdmin();}throw new Error(t(data.error||'请求失败。'));}
  if(data.csrf)state.csrf=data.csrf;return data;
 }catch(e){if(e.name==='AbortError'||e instanceof TypeError)throw new Error(t('连接中断，操作可能已完成。请刷新检查结果，勿重复付款或生成卡密。'));throw e;}finally{clearTimeout(timer);}
}
function notify(text,error=false){const el=document.createElement('div');el.className='toast'+(error?' error':'');el.textContent=text;($('#modal').open?$('#modal-content'):$('#toasts')).append(el);setTimeout(()=>el.remove(),7000);}
function modal(title,sub,content){$('#modal-content').innerHTML=html`<div class="modal-body"><div class="modal-heading"><div><h2 id="modal-title">${esc(title)}</h2><p>${esc(sub)}</p></div><button type="button" class="icon-button" data-action="close" aria-label="关闭对话框">×</button></div>${content}</div>`;if(!$('#modal').open)$('#modal').showModal();I18N.lock(true);}
let pairTimer=null;
function closeModal(){if(visibleCode&&!$('#code-saved')?.checked){notify(t('请先复制并安全保存卡密，再勾选保存确认。'),true);return;}visibleCode=false;clearInterval(pairTimer);pairTimer=null;$('#modal').close();$('#modal-content').replaceChildren();I18N.lock(false);}
async function loadPairings(){
 const box=$('#pair-box');if(!box)return;
 try{
  const data=await api('ops/browser/pair/list',{});
  if(!$('#pair-box'))return;
  box.innerHTML=data.pairings.length?html`<div class="pair-list">${data.pairings.map(p=>html`<div class="pair-row"><span class="pair-code">${esc(p.code)}</span><button class="button secondary small" data-action="pair-approve" data-id="${esc(p.pair_id)}">${esc(t('确认配对'))}</button></div>`).join('')}</div>`:`<p class="muted">${esc(t('暂无等待确认的助手。'))}</p>`;
 }catch(e){if($('#pair-box'))box.innerHTML=`<p class="muted">${esc(e.message)}</p>`;}
}
function errorBox(form,message){const box=$('[data-error]',form);if(box){box.innerHTML=html`<div class="notice error" role="alert">${esc(message)}</div>`;}else notify(message,true);}
function details(rows){return html`<div class="detail-list">${rows.map(([k,v])=>html`<div class="detail-row"><span>${esc(k)}</span><strong><bdi dir="auto">${esc(v)}</bdi></strong></div>`).join('')}</div>`;}
function loading(){return html('<div class="loading">正在载入…</div>');}
function stepper(){const n=state.order?3:state.card?2:1;return html`<div class="stepper" aria-label="兑换进度">${[t('验证卡密'),t('核对账户'),t('查看结果')].map((v,i)=>html`<div class="${n===i+1?'current':n>i+1?'done':''}" ${n===i+1?'aria-current="step"':''}><b>${n>i+1?'✓':i+1}</b><span>${v}</span></div>`).join('')}</div>`;}
const customerContacts=window.CustomerContacts;
function contactSupport(){modal(t('联系客服'),t('选择联系方式，点击打开或复制。'),html`<div class="contact-list">${customerContacts.map(contact=>html`<div class="contact-card"><a href="${esc(contact.url)}" ${contact.url.startsWith('https:')?'target="_blank" rel="noopener noreferrer"':''}><span>${esc(t(contact.label))} ↗</span><strong><bdi dir="ltr">${esc(contact.value)}</bdi></strong></a><button class="button small secondary" data-action="copy-contact" data-contact="${contact.id}">复制</button></div>`).join('')}</div><p class="muted">QQ 跳转需已安装客户端；无法打开时，可复制号码在 QQ 中搜索。</p>`);}
function publicPage(){
 let content='';
 if(state.order){const o=state.order;content=html`<div class="result-icon">${o.status==='succeeded'?'✓':'◷'}</div><h2>${esc(labels[o.status])}</h2><p class="muted result-sub">${o.status==='succeeded'?t('商家已核实充值完成，请回到 ChatGPT 查看。'):o.status==='closed'?t('订单已关闭，停止履约。'):t('订单已交给商家处理，你可以在本页面刷新进度。')}</p>${details([[t('充值方案'),o.plan],[t('充值账户'),o.email],[t('订单编号'),o.id],[t('提交时间'),date(o.created_at)]])}${o.note?html`<div class="notice">${esc(o.note)}</div>`:''}<button class="button full" data-action="refresh-result">刷新处理进度</button><button class="text-button full" data-action="reset">兑换另一张卡密</button>`;
 }else if(state.card){content=html`<div class="card-verified"><span>✓ 卡密验证通过</span><strong>${esc(state.card.plan)}</strong></div><form id="session-form"><details class="session-guide"><summary>如何获取 Session JSON？</summary><ol><li>在自己的浏览器中 <a href="https://chatgpt.com/" target="_blank" rel="noopener noreferrer">登录 ChatGPT ↗</a>。</li><li>登录后打开 <a href="https://chatgpt.com/api/auth/session" target="_blank" rel="noopener noreferrer">官方 Session 页面 ↗</a>。</li><li>复制完整 JSON，粘贴到下方。请勿提供他人的账号或银行卡资料。</li></ol></details><label class="field"><span>Session JSON</span><textarea name="session_json" id="session-json" required maxlength="131072" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder='粘贴完整 JSON，如 { "user": { "email": "…" }, "account": { "id": "…" }, "accessToken": "…", "expires": "…" }'></textarea></label><button type="button" class="button secondary full" data-action="parse">解析并核对账户</button><div id="account-preview"></div><div data-error></div><button type="submit" class="button full" id="submit-session" disabled>确认账户，提交充值 →</button><button type="button" class="text-button full" data-action="reset">更换卡密</button></form>`;
 }else{content=html`<div class="form-title"><span class="mini-icon">⌘</span><h2>兑换你的充值卡</h2><p>无需注册，输入卡密即可开始。</p></div><form id="card-form"><label class="field"><span>专属卡密</span><input name="code" required autocomplete="off" maxlength="64" placeholder="输入 AR- 开头的完整卡密" spellcheck="false"></label><div data-error></div><button class="button full" type="submit">验证卡密 <span>→</span></button></form><div class="form-security"><span>◇</span><p>卡密仅可兑换一次。验证卡密不会消耗卡密，确认账户并提交后才会核销。</p></div>`;}
 $('#app').innerHTML=html`<div class="redeem-layout"><section class="intro"><div class="eyebrow"><i></i> GPT 会员 · 人工履约</div><h1>一张卡密，<br>开启更好的 AI。</h1><p class="intro-sub">把繁琐留给我们，<br>把更多可能留给你。</p><div class="intro-points"><div><span>01</span><div><h3>验证专属卡密</h3><p>确认方案与卡密有效性。</p></div></div><div><span>02</span><div><h3>核对充值账户</h3><p>解析 Session，确认邮箱后提交。</p></div></div><div><span>03</span><div><h3>等待人工处理</h3><p>商家接单支付，结果在此查看。</p></div></div></div><div class="privacy-note">Session 是敏感登录资料，仅提交本人或已获授权的账户。资料加密保存，最多可用 6 小时，履约完成或转入退款时清理。</div><div class="support"><button class="button secondary" data-action="contact-support">联系客服 →</button><p>${esc(t(state.support))}</p></div></section><section class="redeem-panel" aria-label="卡密兑换">${stepper()}<div class="wizard-content">${content}</div></section></div>`;
}
function previewAccount(a){state.previewAccount=a;$('#account-preview').innerHTML=html`<div class="account-confirm">${details([[t('充值邮箱'),a.email],[t('账户 ID'),a.account_id],[t('当前套餐'),a.plan_type]])}<small>以上信息从所填 JSON 读取，尚未在线验证身份。</small></div><label class="checkbox"><input type="checkbox" name="consent" required><span>我确认账户及邮箱无误，并授权商家使用此会话为本人进行本次人工充值。我理解会话可能授予账户访问权限。</span></label>`;$('#submit-session').disabled=false;}
function adminLogin(){return html`<section class="login-panel"><div class="eyebrow">OPERATOR ACCESS</div><h1>管理员登录</h1><p class="muted">仅向获授权人员开放。</p><form id="admin-login"><label class="field"><span>管理员账号</span><input name="username" required maxlength="32" autocomplete="username"></label><label class="field"><span>密码</span><input name="password" type="password" required maxlength="128" autocomplete="current-password"></label><label class="field"><span>动态验证码</span><input name="totp" inputmode="numeric" required pattern="[0-9]{6}" maxlength="6" autocomplete="one-time-code" placeholder="验证器中的 6 位数字"></label><div data-error></div><button class="button full" type="submit">安全登录 →</button></form></section>`;}
function pager(d,type){return d.pages>1?html`<div class="pager"><span>${d.page} / ${d.pages} 页</span><button class="button small secondary" data-action="page" data-type="${type}" data-page="${d.page-1}" ${d.page===1?'disabled':''}>上一页</button><button class="button small secondary" data-action="page" data-type="${type}" data-page="${d.page+1}" ${d.page===d.pages?'disabled':''}>下一页</button></div>`:'';}
function adminOverview({stats:s}){
 return html`<div class="admin-heading"><h1>概览</h1><button class="button secondary small" data-action="refresh-admin">刷新</button></div>
 <div class="metrics"><div><span>已完成订单收入</span><strong>${money(s.sales_cents)}</strong></div>
 <div><span>已完成订单成本</span><strong>${money(s.cost_cents)}</strong></div>
 <div class="profit-metric"><span>合计利润</span><strong class="${s.profit_cents<0?'profit-negative':''}">${money(s.profit_cents)}</strong></div></div>
 <p class="muted finance-caption">按已登记成本和支付流水的完成订单汇总。</p>
 ${s.unrecorded?html`<p class="notice">待补录成本或流水的已完成订单：${s.unrecorded}</p>`:''}
 <div class="metrics activity-metrics"><div><span>待处理订单</span><strong>${s.queued}</strong></div>
 <div><span>处理中</span><strong>${s.processing}</strong></div><div><span>未使用卡密</span><strong>${s.unused_cards}</strong></div></div>`;
}

function adminOrders(d){
 const rows=d.orders.items.map(o=>{
  const canClose=['queued','processing'].includes(o.status)&&(!o.assigned_to||o.assigned_to===state.operator.username);
  return html`<tr><td>${canClose?html`<input class="order-select" type="checkbox" data-order-id="${esc(o.id)}" data-version="${o.version}" aria-label="选择订单">`:''}</td>
  <td><strong>${esc(o.plan)}</strong><small>${esc(o.id.slice(0,8))}${o.agent_name?html` · 代理：${esc(o.agent_name)}`:''}</small></td><td>${esc(o.email)}</td><td>${badge(o.status)}</td>
  <td><span class="badge ${o.login_mode==='cookie'?'active':''}">${o.login_mode==='cookie'?t('含会话 Cookie'):t('仅 accessToken')}</span></td>
  <td>${esc(date(o.created_at))}</td><td><button class="button small secondary" data-action="order" data-id="${esc(o.id)}">进入订单 →</button></td></tr>`;
 }).join('');
 return html`<div class="admin-heading"><h1>充值订单</h1></div>
 <div class="admin-list-tools"><label class="filter">筛选状态 <select id="status-filter"><option value="">全部</option>
 ${['queued','processing','succeeded','refund_pending','refunded','closed'].map(s=>html`<option value="${s}" ${state.filter===s?'selected':''}>${labels[s]}</option>`).join('')}</select></label>
 <div><span class="agent-indicator"><i class="${d.agent_connected?'online':''}"></i>助手 ${d.agent_connected?t('已连接'):t('未连接')}</span>
 <button class="button secondary small" data-action="assistant-help">连接助手</button><button class="button secondary small" data-action="refresh-admin">刷新</button></div></div>
 <div class="order-selection" id="order-selection" hidden><p aria-live="polite">已选订单 <strong id="selected-orders-count">0</strong></p>
 <div><button class="button secondary small" data-action="clear-selection">清除选择</button><button class="button small" data-action="batch-close">批量关闭</button></div></div>
 <div class="table-panel"><div class="table-wrap"><table><thead><tr><th class="order-checkbox-column" scope="col"><input id="select-page-orders" class="order-select" type="checkbox" aria-label="全选本页可关闭订单"></th>
 <th>方案 / 订单</th><th>账户邮箱</th><th>状态</th><th>登录资料</th><th>提交时间</th><th>操作</th></tr></thead><tbody>${rows}</tbody></table>
 ${rows?'':html('<div class="empty">暂无订单。</div>')}</div>${pager(d.orders,'orders')}</div>`;
}

function adminCards(d){
 const rows=d.cards.items.map(c=>html`<tr><td><strong>${esc(c.plan)}</strong><small>尾号 ${esc(c.hint)}${c.agent_name?html` · 代理：${esc(c.agent_name)}`:''}</small></td>
 <td>${money(c.face_cents)}</td><td>${badge(c.status)}</td><td>${esc(date(c.expires_at))}</td>
 <td>${c.status==='active'?html`<button class="button small secondary" data-action="revoke" data-id="${esc(c.id)}">作废</button>`:'—'}</td></tr>`).join('');
 return html`<div class="admin-heading"><h1>卡密管理</h1><button class="button" data-action="generate">＋ 生成卡密</button></div>
 <div class="table-panel"><div class="table-wrap"><table><thead><tr><th>方案 / 卡密尾号</th><th>面值</th><th>状态</th><th>到期时间</th><th>操作</th></tr></thead>
 <tbody>${rows}</tbody></table>${rows?'':html('<div class="empty">暂无卡密。</div>')}</div>${pager(d.cards,'cards')}</div>`;
}

function renderAdmin(){
 const loggedIn=Boolean(state.operator?.mfa_fresh);
 const nav=$('#admin-nav');
 nav.hidden=!loggedIn;
 $('#admin-shell').classList.toggle('has-sidebar',loggedIn);
 for(const link of nav.querySelectorAll('a')){
  if(link.dataset.section===(state.detail?'orders':state.tab))link.setAttribute('aria-current','page');
  else link.removeAttribute('aria-current');
 }
 $('#operator-area').innerHTML=loggedIn?html`<span class="muted">${esc(state.operator.username)}</span><button class="text-button" data-action="logout">退出</button>`:'';
 if(!loggedIn){state.selectedOrders.clear();$('#app').innerHTML=adminLogin();return;}
 if(state.detail){renderOrder();return;}
 const d=state.dashboard;if(!d){$('#app').innerHTML=loading();return;}
 const views={overview:adminOverview,orders:adminOrders,cards:adminCards};
 $('#app').innerHTML=views[state.tab](d);
 syncOrderSelection();
}

function syncOrderSelection(){
 const selectPage=$('#select-page-orders');
 if(!selectPage)return;
 const checks=[...document.querySelectorAll('[data-order-id]')];
 for(const check of checks)check.checked=state.selectedOrders.has(check.dataset.orderId);
 const checked=checks.filter(check=>check.checked).length;
 selectPage.disabled=checks.length===0;
 selectPage.checked=checked>0&&checked===checks.length;
 selectPage.indeterminate=checked>0&&checked<checks.length;
 $('#selected-orders-count').textContent=state.selectedOrders.size;
 $('#order-selection').hidden=state.selectedOrders.size===0;
}

function updateOrderSelection(checks,selected){
 const additions=checks.filter(check=>!state.selectedOrders.has(check.dataset.orderId));
 if(selected&&state.selectedOrders.size+additions.length>MAX_SELECTED_ORDERS){
  notify(t('请选择要关闭的订单，单次最多关闭 200 单。'),true);
 }else{
  for(const check of selected?additions:checks){
   const {orderId,version}=check.dataset;
   if(selected)state.selectedOrders.set(orderId,{id:orderId,version:Number(version)});
   else state.selectedOrders.delete(orderId);
  }
 }
 syncOrderSelection();
}
function addressPanel(id){
 const entry=state.addresses[id];
 const content=entry?.address?details([[t('街道'),entry.address.street],[t('城市'),entry.address.city],[t('州'),html`${entry.address.state_full} (${entry.address.state})`],[t('邮编'),entry.address.postal_code]]):entry?.error?html`<div class="notice error" role="alert">${esc(t(entry.error))}</div>`:html('<p class="muted" role="status">正在获取地址…</p>');
 return html`<section class="space-top" aria-label="地址信息"><h2>地址信息</h2>${content}${entry?.address?html('<button class="button secondary small" data-action="copy-address">复制地址</button>'):''}${entry?.error?html('<button class="button secondary small" data-action="retry-address">重新获取地址</button>'):''}</section>`;
}
async function loadAddress(id){
 state.addresses[id]={loading:true};
 if(state.detail?.id===id)renderOrder();
 try{state.addresses[id]={address:(await api(html`ops/orders/${id}/address`)).address};}
 catch(error){state.addresses[id]={error:error.message};}
 if(state.detail?.id===id)renderOrder();
}
async function loadGeo(id){
 state.geoips[id]={loading:true};
 if(state.detail?.id===id)renderOrder();
 try{state.geoips[id]={geo:(await api(html`ops/orders/${id}/geoip`)).geo};}
 catch(error){state.geoips[id]={error:error.message};}
 if(state.detail?.id===id)renderOrder();
}
function renderOrder(){
 const o=state.detail;
 const canWork=['queued','processing'].includes(o.status);
 const canEdit=!o.assigned_to||o.assigned_to===state.operator.username;
 const meta=o.session_regions||{}, geo=state.geoips[o.id], source=t('Session 附带，未核实'), derived=t('由账单 IP 推断');
 const metaText=keys=>{const value=keys.map(key=>meta[key]).filter(Boolean).join(' / ');return value?`${value} (${source})`:'';};
 const ipRow=meta.ip?`${meta.ip}${geo?.geo?.isp?` (${geo.geo.isp})`:''}`:t('未提供');
 const countryRow=metaText(['country'])||(geo?.geo&&(geo.geo.country_code||geo.geo.country)?`${geo.geo.country_code||geo.geo.country} (${derived})`:'');
 const cityRow=metaText(['region','area'])||(geo?.geo?.city?`${geo.geo.city} (${derived})`:'');
 const accountRows=[[t('邮箱'),o.email],[t('Session 套餐'),o.plan_type],
  [t('账单IP'),ipRow],[t('账单国家'),countryRow||t('未提供')],[t('账单城市'),cityRow||t('未提供')],[t('面值'),money(o.face_cents)],
  [t('代理出口'),o.proxy?`${o.proxy.label} (${o.proxy.country||'—'}) · ${o.proxy.protocol}://${o.proxy.host}`:t('未使用代理')],
   [t('支付卡'),o.payment_card?`${o.payment_card.brand.toUpperCase()} ···· ${o.payment_card.last4}`:t('未选择')],
   [t('代理归属'),o.agent_name||t('主站')],
   [t('接手管理员'),o.assigned_to||t('尚未接手')],[t('提交时间'),date(o.created_at)]];
 if(canWork)accountRows.push([t('登录资料可用至'),date(o.credential_expires_at)]);
 const geoRetry=geo?.error?html`<button class="text-button" data-action="retry-geo">${t('重新查询账单 IP 归属地')}</button>`:'';
 const browserTools=canWork?html`<h2>专用浏览器</h2>
 ${!o.credential_available?html('<div class="notice">登录资料已过期或清理，不能再创建支付单。</div>'):''}
 <button class="button full" data-action="launch" ${!o.credential_available||!canEdit?'disabled':''}>创建支付单并打开支付页 →</button>
 <p class="muted">${o.identity_verified?t('✓ 助手报告：已在线核对账户身份。'):o.browser_status==='pending'?t('正在等待助手接收任务，请稍后刷新。'):t('尚未通过助手在线核对身份。')} 支付前仍需核对页面上的邮箱、方案及金额。</p>
 <button class="text-button" data-action="assistant-help">如何连接管理员浏览器助手？</button>${addressPanel(o.id)}`:'';
 const cardPanel=o.payment_card?html`<h2 class="space-top">支付卡</h2>
 ${details([[t('卡片'),`${o.payment_card.brand.toUpperCase()} ···· ${o.payment_card.last4}`],[t('账单国'),o.payment_card.billing_country||'—'],[t('状态'),o.payment_card.used_at?t('已使用'):t('已预留')],[t('使用时间'),o.payment_card.used_at?date(o.payment_card.used_at):t('未使用')]])}
 ${o.payment_card.status==='reserved'&&canEdit?html`<button class="button secondary full" data-action="release-card">解除支付卡</button>`:''}
 <p class="muted">一张卡只能用于一个订单；登记支付成功后会自动记录使用时间并擦除完整卡号。</p>`:html`<h2 class="space-top">支付卡</h2>
 <button class="button secondary full" data-action="bind-card" ${canWork&&canEdit?'':'disabled'}>选择支付卡</button>
 <p class="muted">可跳过；如使用卡池中的卡，请先绑定，登记支付成功时会自动标记为已使用。</p>`;
 const financials=o.status==='succeeded'?html`${details([[t('实际人民币成本'),o.cost_cents?money(o.cost_cents):t('待补录')],
  [t('支付流水'),o.payment_reference||t('待补录')],[t('订单利润'),o.profit_cents==null?t('待补录'):money(o.profit_cents)]])}
 <button class="button secondary" data-action="transition" data-op="set_cost" ${canEdit?'':'disabled'}>编辑订单成本</button>`:'';
 $('#app').innerHTML=html`<button class="text-button detail-back" data-action="back-orders">← 返回订单列表</button>
 <div class="admin-heading"><div><h1>${esc(o.plan)}</h1><p class="muted mono">${esc(o.id)}</p></div>${badge(o.status)}</div>
 <div class="order-layout"><section class="panel"><h2>充值账户</h2>${details(accountRows)}${geoRetry}${browserTools}${cardPanel}</section>
 <section class="panel"><h2>处理订单</h2>
 ${o.status==='queued'&&canEdit?html('<button class="button full" data-action="transition" data-op="start">接手并开始处理</button>'):''}
 ${o.status==='processing'&&canEdit?html('<button class="button full" data-action="transition" data-op="complete">登记支付成功</button>'):''}
 ${canWork&&canEdit?html('<button class="button full secondary space-top" data-action="transition" data-op="refund">停止处理，转入退款</button><button class="button full secondary space-top" data-action="transition" data-op="close">关闭订单</button>'):''}
 ${o.status==='refund_pending'&&canEdit?html('<button class="button full" data-action="transition" data-op="confirm_refund">登记实际退款</button>'):''}
 ${financials}${o.status==='refunded'?details([[t('退款流水'),o.refund_reference]]):''}
 ${o.status==='closed'?html('<p class="muted">订单已关闭，停止履约。</p>'):''}
 ${o.note?html`<div class="notice space-top">${esc(o.note)}</div>`:''}
 <button class="text-button full" data-action="refresh-detail">刷新状态</button></section></div>`;
}
async function loadAdmin(){const q=new URLSearchParams({page:state.page,cards_page:state.cardsPage,status:state.filter});state.dashboard=await api('ops/dashboard?'+q);renderAdmin();}
async function loadOrder(id){state.detail=(await api('ops/orders/'+id)).order;renderAdmin();if(['queued','processing'].includes(state.detail.status)&&!state.addresses[id])await loadAddress(id);const meta=state.detail.session_regions||{};if(meta.ip&&!state.geoips[id])await loadGeo(id);}
function amount(value){value=I18N.digits(value);if(!/^(0|[1-9]\d{0,6})(\.\d{1,2})?$/.test(value))throw new Error(t('金额格式不正确，最多两位小数。'));const [a,b='']=value.split('.');return Number(a)*100+Number(b.padEnd(2,'0'));}
function field(label,name,placeholder='',type='text'){return html`<label class="field"><span>${esc(label)}</span><input name="${name}" type="${type}" required maxlength="120" placeholder="${esc(placeholder)}" autocomplete="off"></label>`;}
async function action(el){const a=el.dataset.action;
 if(a==='contact-support'){contactSupport();return;}
 if(a==='copy-contact'){const contact=customerContacts.find(item=>item.id===el.dataset.contact);if(contact){$('#modal-content').querySelectorAll('.toast').forEach(node=>node.remove());try{await navigator.clipboard.writeText(contact.value);notify(t('联系方式已复制。'));}catch{notify(t('复制失败，请手动选中联系方式复制。'),true);}}return;}
 if(a==='close'){closeModal();return;}
 if(a==='reset'){await api('redemption/reset',{});state.card=null;state.order=null;state.preview=null;publicPage();return;}
 if(a==='parse'){const form=$('#session-form'),raw=form.elements.session_json.value;const account=(await api('redemption/preview',{session_json:raw})).account;state.preview=raw;state.requestKey=crypto.randomUUID();previewAccount(account);$('[data-error]',form).replaceChildren();return;}
 if(a==='refresh-result'){const d=await api('redemption/state');state.order=d.order||null;state.card=d.card||null;publicPage();return;}
 if(a==='logout'){await api('admin/logout',{});state.operator=null;state.detail=null;state.dashboard=null;state.addresses={};renderAdmin();return;}
 if(a==='refresh-admin'){await loadAdmin();return;}
 if(a==='clear-selection'){state.selectedOrders.clear();syncOrderSelection();return;}
 if(a==='batch-close'){
  modal(t('批量关闭'),t('仅关闭尚未扣款的订单。订单记录会保留。'),html`<form id="batch-close-form">
  ${details([[t('已选订单'),state.selectedOrders.size]])}
  <label class="checkbox"><input name="confirmed" type="checkbox" required><span>确认选中的订单尚未扣款。</span></label>
  <div data-error></div><button class="button full" type="submit">确认关闭</button></form>`);
  return;
 }
 if(a==='page'){if(el.dataset.type==='orders')state.page=Number(el.dataset.page);else state.cardsPage=Number(el.dataset.page);await loadAdmin();return;}
 if(a==='order'){await loadOrder(el.dataset.id);return;}
 if(a==='back-orders'){state.detail=null;await loadAdmin();return;}
 if(a==='retry-address'){await loadAddress(state.detail.id);return;}
 if(a==='retry-geo'){await loadGeo(state.detail.id);return;}
 if(a==='copy-address'){const address=state.addresses[state.detail.id]?.address;if(address){try{await navigator.clipboard.writeText(html`${address.street}\n${address.city}, ${address.state} ${address.postal_code}`);notify(t('地址已复制。'));}catch{notify(t('复制失败，请手动选中地址复制。'),true);}}return;}
 if(a==='refresh-detail'){await loadOrder(state.detail.id);return;}
 if(a==='generate'){
  const {items}=await api('ops/cards/generate');
  const title=t('生成一张充值卡');
  const description=t('卡密不绑定网站账号，持有卡密的人可以提交一次充值。');
  if(!items.length){modal(title,description,html`<p class="notice">暂无可生成卡密的上架商品。</p>`);return;}
  modal(title,description,html`<form id="generate-form">
   <label class="field"><span>充值方案</span><select name="product_id" required>
    <option value="">选择上架商品</option>
    ${items.map(product=>html`<option value="${esc(product.id)}" data-price="${esc(product.sale_cents)}">${esc(product.name)} · ${esc(money(product.sale_cents))}</option>`).join('')}
   </select></label>
   <label class="field"><span>人民币面值（元）</span><input name="face" readonly></label>
   ${field(t('卡密有效期（天）'),'days',t('1–365 天'),'number')}
   <div data-error></div><button class="button full" type="submit" disabled>生成卡密</button></form>`);
  const form=$('#generate-form'),select=form.elements.product_id;
  form.elements.days.value='30';
  select.addEventListener('change',()=>{
   const price=Number(select.selectedOptions[0]?.dataset.price);
   form.elements.face.value=price>0?(price/100).toFixed(2):'';
   $('[type="submit"]',form).disabled=!(price>0);
  });
  return;
 }
 if(a==='copy'){try{await Promise.race([navigator.clipboard.writeText($('#code-output').textContent),new Promise((_,reject)=>setTimeout(reject,2500))]);notify(t('已复制。请通过私密渠道交付卡密。'));}catch{notify(t('请手动选中完整卡密复制。'),true);}return;}
 if(a==='revoke'){modal(t('作废未使用卡密'),t('作废后无法兑换。已兑换卡密只能从订单处理退款。'),html`<form id="revoke-form" data-id="${el.dataset.id}"><label class="checkbox"><input type="checkbox" required><span>确认作废该卡密。</span></label><div data-error></div><button class="button full danger" type="submit">确认作废</button></form>`);return;}
 if(a==='assistant-help'){modal(t('连接管理员浏览器助手'),t('在本机项目目录运行；需要安装 Chrome。'),html`<p class="muted">首次使用安装浏览器依赖：</p><pre>uv pip install --python .venv/bin/python --require-hashes -r requirements-browser.txt</pre><h3>配对新助手</h3><p class="muted">助手启动后会显示 6 位配对码并在下方等待确认，核对两端一致后点击确认。凭据只保存在助手本机，之后启动无需输入密码或动态验证码。</p><div id="pair-box">${loading()}</div><h3>付款专用浏览器</h3><p class="muted">先关闭旧的助手和付款窗口。首次配置直接打开普通独立 Chrome（不连接自动化助手），在新窗口里手动登录 Google、设置付款方式，然后关闭整个窗口。无需把账号、密码或银行卡写入配置文件。如开启同步，仅启用所需付款资料，不同步订单历史和标签页。</p><pre>.venv/bin/python scripts/fulfillment_browser.py --setup-payment-browser</pre><p class="muted">日常启动（一次处理一单）：</p><pre>.venv/bin/python scripts/fulfillment_browser.py --server https://ai.ringguard.app --browser-mode payment</pre><p class="muted">付款模式启动同一份 Chrome 资料，通过本机随机端口连接，复用 Google/付款设置。订单网站会话在启动、结束和退出时清理；本单登记后付款窗口保持打开，下一单直接在同一窗口打开。Google 登录和自动填卡是否可用，以实际浏览器为准。</p><h3>临时浏览器</h3><p class="muted">每单独立临时窗口，不保留 Google/付款资料：</p><pre>.venv/bin/python scripts/fulfillment_browser.py --server https://ai.ringguard.app</pre>`);clearInterval(pairTimer);loadPairings();pairTimer=setInterval(loadPairings,4000);return;}
 if(a==='pair-approve'){await api('ops/browser/pair/approve',{pair_id:el.dataset.id});notify(t('已确认配对。请回到助手终端查看连接结果。'));loadPairings();return;}
 if(a==='bind-card'){
  const {items}=await api('ops/payment-cards?status=available');
  const country=(state.detail.session_regions||{}).country||'';
  const agent=state.detail.agent_id||null;
  const usable=items.filter(card=>(card.agent_id||null)===agent&&(!country||card.billing_country===country));
  modal(t('选择支付卡'),t('只显示可用且账单国与会话国一致的卡。'),usable.length?html`<form id="bind-card-form">
   <label class="field"><span>支付卡</span><select name="card_id" required><option value="">选择支付卡</option>
   ${usable.map(card=>html`<option value="${esc(card.id)}">${esc(card.label)} · ${esc(card.brand.toUpperCase())} ···· ${esc(card.last4)} · ${esc(card.billing_country||'—')}</option>`).join('')}</select></label>
   <p class="muted">绑定后这张卡会为本单保留，其他订单不能再用；登记支付成功后自动标记为已使用。</p>
   <div data-error></div><button class="button full" type="submit">绑定支付卡</button></form>`:html`<p class="notice">没有可用的支付卡。请先在支付卡池添加，或确认账单国与会话国一致。</p>`);
  return;
 }
 if(a==='release-card'){
  modal(t('解除支付卡'),t('只有确认没有扣款时才解除。'),html`<form id="release-card-form" data-id="${esc(state.detail.payment_card.id)}">
   <label class="checkbox"><input name="confirmed" type="checkbox" required><span>确认这张卡没有扣款，可以释放。</span></label>
   <div data-error></div><button class="button full danger" type="submit">解除绑定</button></form>`);
  return;
 }
 if(a==='launch'){await api(html`ops/orders/${state.detail.id}/launch`,{version:state.detail.version,request_key:crypto.randomUUID()});notify(t('任务已交给本机助手。请核对打开窗口中的账户后手动付款。'));await loadOrder(state.detail.id);return;}
 if(a==='transition'){
  const op=el.dataset.op;
  const titles={start:'接手订单',complete:'登记真实支付成功',set_cost:'编辑订单成本',close:'关闭订单',refund:'停止履约，转入退款',confirm_refund:'登记实际退款'};
  let inputs='';
  if(op==='complete'||op==='set_cost')inputs=field(t('实际人民币成本（元）'),'cost',t('包含卡费与汇兑费用'));
  if(op==='complete'||(op==='set_cost'&&(state.detail.payment_reference||'').length<6))inputs+=field(t('真实平台支付流水'),'reference',t('至少 6 位，不可重复'));
  if(op==='refund')inputs=field(t('退款原因（用户可见）'),'note',t('核实是否扣款后填写'));
  if(op==='confirm_refund')inputs=field(t('真实退款流水'),'reference',t('至少 6 位，不可重复'));
  const guidance=op==='close'?'仅关闭尚未扣款的订单。订单记录会保留。':'请以真实平台与银行记录为准，勿因页面重试重复付款。';
  const agreement=op==='close'?'确认订单尚未扣款。':'已核对账户及实际处理情况，确认本次登记。';
  modal(t(titles[op]),t(guidance),html`<form id="transition-form" data-op="${op}" data-id="${esc(state.detail.id)}" data-version="${state.detail.version}">
  ${inputs}<label class="checkbox"><input name="confirmed" type="checkbox" required><span>${esc(t(agreement))}</span></label>
  <div data-error></div><button class="button full" type="submit">确认</button></form>`);
  if(op==='set_cost'&&state.detail.cost_cents>0)$('#transition-form').elements.cost.value=(state.detail.cost_cents/100).toFixed(2);
  return;
 }
}
async function submit(form){const d=Object.fromEntries(new FormData(form));if(d.totp)d.totp=I18N.digits(d.totp);
 if(form.id==='card-form'){state.card=(await api('redemption/verify',{code:d.code})).card;state.preview=null;publicPage();}
 if(form.id==='session-form'){if(state.preview!==d.session_json)throw new Error(t('Session 已修改，请重新解析并核对账户。'));const r=await api('redemption/submit',{session_json:d.session_json,consent:d.consent==='on',request_key:state.requestKey});form.reset();state.preview=null;state.order=r.order;publicPage();}
 if(form.id==='admin-login'){const r=await api('admin/login',d);state.operator=r.operator;await loadAdmin();}
 if(form.id==='generate-form'){form.dataset.key||=crypto.randomUUID();const r=await api('ops/cards/generate',{product_id:d.product_id,sale_cents:Number(form.elements.product_id.selectedOptions[0]?.dataset.price),valid_days:Number(I18N.digits(d.days)),request_key:form.dataset.key});visibleCode=true;modal(t('卡密已生成'),t('完整卡密仅显示这一次，请立即保存并私密交付。'),html`${details([[t('充值方案'),r.card.plan],[t('面值'),money(r.card.face_cents)],[t('到期时间'),date(r.card.expires_at)]])}<div id="code-output" class="code-output">${esc(r.code)}</div><button class="button full" data-action="copy">复制完整卡密</button><label class="checkbox"><input id="code-saved" type="checkbox"><span>我已安全保存，了解关闭后无法找回原卡密。</span></label><button class="button secondary full" data-action="close">保存完成，关闭</button>`);await loadAdmin();}
 if(form.id==='revoke-form'){await api('ops/cards/'+form.dataset.id+'/revoke',{});closeModal();await loadAdmin();}
 if(form.id==='bind-card-form'){await api('ops/payment-cards/'+d.card_id+'/reserve',{order_id:state.detail.id});closeModal();await loadOrder(state.detail.id);}
 if(form.id==='release-card-form'){await api('ops/payment-cards/'+form.dataset.id+'/release',{confirmed:d.confirmed==='on'});closeModal();await loadOrder(state.detail.id);}
 if(form.id==='transition-form'){
  const {id,op,version}=form.dataset;
  const result=await api(`ops/orders/${id}/transition`,{action:op,version:Number(version),confirmed:d.confirmed==='on',cost_cents:d.cost?amount(d.cost):undefined,reference:d.reference,note:d.note});
  state.detail=result.order;
  state.selectedOrders.delete(id);
  closeModal();
  renderAdmin();
 }
 if(form.id==='batch-close-form'){
  const result=await api('ops/orders/batch-close',{orders:[...state.selectedOrders.values()],confirmed:d.confirmed==='on'});
  state.selectedOrders.clear();
  await loadAdmin();
  if(!result.failed){closeModal();notify(`${t('已关闭')} ${result.closed}`);return;}
  modal(t('批量关闭结果'),t('请核对失败原因后重新选择订单。'),html`${details([[t('已关闭'),result.closed],[t('未关闭'),result.failed]])}
  <ul>${result.results.filter(item=>!item.ok).map(item=>html`<li><bdi>${esc(item.id.slice(0,8))}</bdi> · ${esc(t(item.error))}</li>`).join('')}</ul>`);
 }
}
document.addEventListener('click',e=>{const el=e.target.closest('[data-action]');if(!el||el.disabled)return;if(el.tagName==='BUTTON')e.preventDefault();el.disabled=true;Promise.resolve(action(el)).catch(err=>{const form=el.closest('form');form?errorBox(form,err.message):notify(err.message,true);}).finally(()=>el.disabled=false);});
document.addEventListener('submit',e=>{const form=e.target;if(!(form instanceof HTMLFormElement))return;e.preventDefault();if(form.dataset.busy==='true')return;form.dataset.busy='true';const b=$('[type="submit"]',form);if(b)b.disabled=true;const box=$('[data-error]',form);if(box)box.replaceChildren();submit(form).catch(err=>errorBox(form,err.message)).finally(()=>{form.dataset.busy='false';if(b)b.disabled=false;});});
document.addEventListener('input',e=>{if(e.target.name==='totp')e.target.value=I18N.digits(e.target.value);if(e.target.id==='session-json'){state.preview=null;$('#account-preview').replaceChildren();$('#submit-session').disabled=true;}});
function switchLanguage(value){
 if($('#modal').open||[...document.forms].some(form=>form.dataset.busy==='true')){$('#language-select').value=I18N.language;return;}
 const forms=[...document.forms].map(form=>({id:form.id,fields:[...form.elements].filter(el=>el.name).map(el=>({name:el.name,value:el.value,checked:el.checked})),error:$('[data-error]',form)?.textContent}));
 I18N.setLanguage(value);
 if(ADMIN)renderAdmin();else{publicPage();if(state.card&&state.preview&&state.previewAccount)previewAccount(state.previewAccount);}
 for(const saved of forms){const form=document.getElementById(saved.id);if(!form)continue;for(const field of saved.fields){const el=form.elements.namedItem(field.name);if(el){el.value=field.value;if(el.type==='checkbox')el.checked=field.checked;}}if(saved.error)errorBox(form,t(saved.error));}
}
document.addEventListener('change',e=>{
 const input=e.target;
 if(input.id==='language-select'){switchLanguage(input.value);return;}
 if(input.id==='select-page-orders'){updateOrderSelection([...document.querySelectorAll('[data-order-id]')],input.checked);return;}
 if(input.hasAttribute('data-order-id')){updateOrderSelection([input],input.checked);return;}
 if(input.id==='status-filter'){
  state.filter=input.value;state.page=1;state.selectedOrders.clear();
  loadAdmin().catch(err=>notify(err.message,true));
 }
});
$('#modal').addEventListener('cancel',e=>{e.preventDefault();closeModal();});
(async()=>{try{const s=await api('session');state.support=s.support;state.operator=s.operator;if(ADMIN){if(state.operator?.mfa_fresh)await loadAdmin();else renderAdmin();}else{const r=await api('redemption/state');state.card=r.card||null;state.order=r.order||null;publicPage();polling=setInterval(async()=>{if(state.order&&!['succeeded','refunded','closed'].includes(state.order.status)&&!document.hidden){try{const r=await api('redemption/state');if(r.order&&JSON.stringify(r.order)!==JSON.stringify(state.order)){state.order=r.order;publicPage();}}catch{/* Keep last known result; manual refresh reports errors. */}}},8000);}}catch(e){$('#app').innerHTML=html`<div class="panel empty"><h2>暂时无法加载</h2><p>${esc(e.message)}</p><a class="button" href="${ADMIN?'/admin':'/redeem'}">重新载入</a></div>`;}})();
