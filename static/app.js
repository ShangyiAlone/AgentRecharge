'use strict';

const $ = (selector, root = document) => root.querySelector(selector);
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
const money = (cents) => new Intl.NumberFormat('zh-CN', {style:'currency', currency:'CNY'}).format((cents || 0) / 100);
const date = (value) => new Date(value).toLocaleString('zh-CN', {month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false});
const shortId = (value) => value.slice(0, 8).toUpperCase();
const labels = {unpaid:'待确认收款', issued:'已发卡', closed:'已关闭', queued:'待处理', processing:'充值中', succeeded:'已完成', refund_pending:'待退款', refunded:'已线下退款'};
const badge = (status) => `<span class="badge ${esc(status)}">${esc(labels[status] || status)}</span>`;
const state = {user:null, csrf:'', products:[], support:'', route:'home', orders:null, purchases:null, ops:null, opsTab:'queue', ordersTab:'orders', redeemPlatform:'GPT', pendingProductId:null, ordersPage:1, purchasesPage:1, opsOrdersPage:1, opsPurchasesPage:1, orderFilter:'', purchaseFilter:'', loading:false};
// 管理员入口页（/admin）专用：只提供登录与运营后台，不暴露任何用户功能入口。
const ADMIN = document.body.dataset.admin === 'true';
const loginLabel = ADMIN ? '管理员登录' : '登录 / 注册';
const aiServices = [
  {platform:'GPT', name:'GPT 充值', caption:'ChatGPT', mark:'G', style:'gpt', description:'写作、学习、工作，让灵感更进一步。'},
  {platform:'Claude', name:'Claude 充值', caption:'Claude', mark:'✳', style:'claude', description:'阅读、思考、创作，陪你把想法展开。'},
];
let renderSequence = 0;
let voucherVisible = false;

async function api(path, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 20000);
  try {
    const response = await fetch(`/api/${path}`, {
      method:body === undefined ? 'GET' : 'POST', credentials:'same-origin', cache:'no-store',
      headers:body === undefined ? {} : {'Content-Type':'application/json', 'X-CSRFToken':state.csrf},
      body:body === undefined ? undefined : JSON.stringify(body), signal:controller.signal,
    });
    const payload = await response.json().catch(() => ({error:'服务暂时不可用，请稍后重试。'}));
    if (!response.ok) throw new Error(payload.error || '操作失败，请稍后再试。');
    if (payload.csrf) state.csrf = payload.csrf;
    return payload;
  } catch (error) {
    if (error.name === 'AbortError' || error instanceof TypeError) {
      throw new Error('连接中断，操作可能已成功。请刷新查询状态，勿重复付款或重复发卡。');
    }
    throw error;
  } finally { clearTimeout(timer); }
}

function toast(message, error = false) {
  const element = document.createElement('div');
  element.className = `toast${error ? ' error' : ''}`;
  element.textContent = message;
  if ($('#modal').open) {
    element.setAttribute('role', 'status');
    $('#modal-content').append(element);
  } else $('#toasts').append(element);
  setTimeout(() => element.remove(), error ? 10000 : 6000);
}

function heading(title, subtitle) {
  return `<div class="page-heading"><h1>${esc(title)}</h1><p>${esc(subtitle)}</p></div>`;
}

function metric(label, value, note, icon = '↗', unit = '') {
  return `<div class="metric"><div class="metric-label">${esc(label)}</div><span class="metric-icon">${icon}</span><div class="metric-value">${esc(value)}${unit ? `<small>${esc(unit)}</small>` : ''}</div><div class="metric-note">${esc(note)}</div></div>`;
}

function empty(title, text, action = '') {
  return `<div class="empty"><div class="empty-symbol">◫</div><h3>${esc(title)}</h3><p>${esc(text)}</p>${action}</div>`;
}

function loginPrompt() {
  return `<div class="panel narrow">${empty('登录后继续', '用同一个账号领取卡密、兑换和查看进度。', `<button class="button" data-action="login">${loginLabel} →</button>`)}</div>`;
}

function serviceCards() {
  return aiServices.map(service => {
    const plans = state.products.filter(p => p.platform === service.platform);
    const price = plans.length ? money(Math.min(...plans.map(p => p.sale_cents))) + (plans.length > 1 ? ' 起' : '') : '价格待确认';
    return `<article class="ai-card ${service.style}"><div class="service-identity"><span class="ai-mark" aria-hidden="true">${service.mark}</span><span>${service.caption}</span></div><h2>${service.name}</h2><p>${service.description}</p><div class="service-price">${esc(price)}<small>人民币结算 · 人工处理</small></div><button class="button full" data-action="service" data-platform="${service.platform}">${plans.length ? '选择' : '咨询'}${service.name} <span>→</span></button></article>`;
  }).join('');
}

function pager(data, kind) {
  if (!data || data.pages <= 1) return '';
  return `<div class="pager"><span>共 ${data.total} 条 · ${data.page} / ${data.pages} 页</span><button class="button secondary small" data-action="page" data-kind="${kind}" data-page="${data.page - 1}" ${data.page <= 1 ? 'disabled' : ''}>上一页</button><button class="button secondary small" data-action="page" data-kind="${kind}" data-page="${data.page + 1}" ${data.page >= data.pages ? 'disabled' : ''}>下一页</button></div>`;
}

function ordersTable(data, operator = false, compact = false) {
  if (!data?.items.length) return `<div class="panel">${empty('还没有充值订单', '有卡密就可以提交充值，进度会显示在这里。', '<a class="button secondary small" href="#redeem">兑换卡密 →</a>')}</div>`;
  if (!operator) return `<div class="order-list">${data.items.map(o => `<article class="order-card"><div><strong>${esc(o.product_name)}</strong><p>${esc(o.account)} · ${esc(date(o.created_at))}</p></div><div class="order-card-right">${badge(o.status)}<span>${money(o.sale_cents)}</span><button class="button secondary small" data-action="order-detail" data-id="${o.id}">查看详情</button></div></article>`).join('')}</div>${pager(data, 'orders')}`;
  const rows = (compact ? data.items.slice(0, 4) : data.items).map((o) => {
    let actions = `<button class="button secondary small" data-action="order-detail" data-id="${o.id}">详情</button>`;
    if (operator) {
      if (o.status === 'queued') actions = `<button class="button small" data-action="order-start" data-id="${o.id}">开始处理</button>`;
      if (o.status === 'processing') actions = `<button class="button small" data-action="order-complete" data-id="${o.id}">登记完成</button>`;
      if (['queued','processing'].includes(o.status)) actions += `<button class="button secondary small" data-action="order-refund" data-id="${o.id}">退款</button>`;
      if (o.status === 'refund_pending') actions = `<button class="button secondary small" data-action="order-confirm_refund" data-id="${o.id}">确认已退款</button>`;
    }
    return `<tr><td><strong>${esc(o.product_name)}</strong><small class="mono">${shortId(o.id)} · ${esc(o.platform)}</small></td><td>${operator ? `<strong>${esc(o.buyer)}</strong>` : ''}<span class="account-line">${esc(o.account)}</span></td><td>${money(o.sale_cents)}${operator && o.cost_cents !== null ? `<br><small>成本 ${money(o.cost_cents)}</small>` : ''}</td><td>${badge(o.status)}</td><td>${esc(date(o.created_at))}</td><td><div class="row-actions">${actions}</div></td></tr>`;
  }).join('');
  return `<div class="panel table-panel"><div class="table-wrap"><table><thead><tr><th>充值服务 / 订单号</th><th>${operator ? '购买者 / ' : ''}充值账户</th><th>金额</th><th>状态</th><th>提交时间</th><th>操作</th></tr></thead><tbody>${rows}</tbody></table></div>${compact ? '' : pager(data, operator ? 'opsOrders' : 'orders')}</div>`;
}

function purchasesTable(data, operator = false) {
  if (!data?.items.length) return `<div class="panel">${empty('暂无购卡申请', '提交服务申请后，商家会与你确认付款方式并核实到账。')}</div>`;
  if (!operator) return `<div class="order-list">${data.items.map(p => `<article class="order-card"><div><strong>${esc(p.product_name)}</strong><p>申请号 ${shortId(p.id)} · ${esc(date(p.created_at))}</p></div><div class="order-card-right">${badge(p.status)}<span>${money(p.sale_cents)}</span><button class="button secondary small" data-action="purchase-detail" data-id="${p.id}">查看详情</button></div></article>`).join('')}</div>${pager(data, 'purchases')}`;
  const rows = data.items.map((p) => {
    let actions = `<button class="button secondary small" data-action="purchase-detail" data-id="${p.id}">详情</button>`;
    if (operator && p.status === 'unpaid') actions = `<button class="button small" data-action="issue" data-id="${p.id}">确认收款 / 发卡</button><button class="button secondary small" data-action="close-purchase" data-id="${p.id}">关闭</button>`;
    if (operator && p.status === 'issued') actions = `<button class="button secondary small" data-action="reissue" data-id="${p.id}">重置卡密</button><button class="button secondary small" data-action="close-purchase" data-id="${p.id}">未兑换退款</button>`;
    return `<tr><td><strong>${esc(p.product_name)}</strong><small class="mono">${shortId(p.id)}</small></td>${operator ? `<td>${esc(p.buyer)}</td>` : ''}<td>${money(p.sale_cents)}</td><td>${badge(p.status)}</td><td>${esc(date(p.created_at))}</td><td><div class="row-actions">${actions}</div></td></tr>`;
  }).join('');
  return `<div class="panel table-panel"><div class="table-wrap"><table><thead><tr><th>服务 / 申请号</th>${operator ? '<th>绑定购买者</th>' : ''}<th>应付人民币</th><th>状态</th><th>申请时间</th><th>操作</th></tr></thead><tbody>${rows}</tbody></table></div>${pager(data, operator ? 'opsPurchases' : 'purchases')}</div>`;
}

function homePage() {
  return `<section class="welcome"><span class="welcome-label"><i></i> 专注 GPT 与 Claude</span><h1>让更好的 AI，<br class="mobile-break">成为你的日常。</h1><p>少一点充值的麻烦，多一点探索的可能。</p></section><section class="ai-services" aria-label="选择 AI 充值服务">${serviceCards()}</section><div class="quick-redeem"><span>已经有卡密？</span><a href="#redeem">直接兑换 →</a></div><div class="simple-steps" aria-label="充值流程"><span><b>1</b> 选服务</span><span class="step-arrow">→</span><span><b>2</b> 付款领卡</span><span class="step-arrow">→</span><span><b>3</b> 兑换后人工处理</span></div>`;
}

function catalogPage() {
  return homePage();
}

function redeemPage() {
  return heading('兑换卡密', '选好服务，填写卡密和充值账户即可。') +
    (state.user ? `<form class="panel form-panel narrow" id="redeem-form"><div class="service-toggle" role="group" aria-label="选择充值平台">${aiServices.map(s => `<button type="button" class="service-choice ${s.style} ${state.redeemPlatform === s.platform ? 'selected' : ''}" data-action="redeem-platform" data-platform="${s.platform}" aria-pressed="${state.redeemPlatform === s.platform}">${s.name}</button>`).join('')}</div><label class="field"><span>卡密</span><input name="code" required minlength="10" maxlength="64" autocomplete="off" placeholder="粘贴 AR- 开头的完整卡密" class="mono"></label><label class="field"><span>充值账户 ID / 邮箱</span><input name="account" required minlength="3" maxlength="128" autocomplete="off" pattern="[A-Za-z0-9@._+\-]{3,128}" placeholder="填写你已与商家确认的账户"><small>仅用于核对账户，请勿填写密码或银行卡资料。</small></label><label class="field"><span>登录会话（选填，会话代充专用）</span><textarea id="session-input" name="session" maxlength="4096" autocomplete="off" class="mono" rows="3" placeholder="按所选平台粘贴对应 Cookie 值"></textarea><small id="session-help">GPT：chatgpt.com 的 __Secure-next-auth.session-token；Claude：claude.ai 的 sessionKey（sk-ant-sid01- 开头）。</small></label><label class="checkbox"><input type="checkbox" name="session_consent"><span>我同意将我的登录会话提供给商家用于本次充值，并理解其仅在履约期间使用，订单完成或退款后立即删除。</span></label><label class="checkbox"><input type="checkbox" name="acknowledged" required><span>已核对账户归属，理解充值由商家人工处理。</span></label><div data-form-error></div><button class="button full" type="submit">提交${state.redeemPlatform}充值 →</button><p class="form-footnote">卡密绑定购买账号，发卡后 30 天有效。会话凭证加密存储，仅商家在受控浏览器中使用。</p></form>` : loginPrompt());
}

function ordersPage() {
  return heading('我的订单', '付款、领卡和充值进度，都在这里。') +
    (state.user ? `<div class="orders-toolbar"><div class="tabs"><button class="tab ${state.ordersTab === 'orders' ? 'active' : ''}" data-action="orders-tab" data-tab="orders">充值进度</button><button class="tab ${state.ordersTab === 'purchases' ? 'active' : ''}" data-action="orders-tab" data-tab="purchases">购卡记录</button></div><button class="sync-button" data-action="refresh">刷新进度</button></div>${state.ordersTab === 'orders' ? ordersTable(state.orders) : purchasesTable(state.purchases)}` : loginPrompt());
}

function helpPage() {
  const faqs = [
    ['如何购买和使用卡密？','在首页选择 GPT 或 Claude，再选择方案、登录并申请购卡。通过原联系渠道与商家确认付款方式。核实到账后商家会私密交付卡密。在「兑换卡密」填写卡密与充值账户，即可提交人工处理。'],
    ['需要提供平台的哪些资料？','只提交平台允许用于充值的公开账号 ID 或邮箱。不要提交密码、Cookie、会话 Token、银行卡或 CVV。若服务需要账户授权，应使用平台官方授权流程；当前版本尚未接入 OAuth。'],
    ['卡密为什么无法兑换？','请确认登录的是购卡时的账号，复制了完整卡密，且未超过发卡后的 30 天有效期。卡密只允许兑换一次。若卡密丢失，请联系商家，未核销卡密可重置，旧卡密随即失效。'],
    ['充值失败、填错账号或卡密到期怎么办？','请尽快联系商家。未开始履约可申请退款；已开始履约需先确认是否实际支付，避免重复付款。过期未兑换卡密可由商家办理线下退款。页面显示「待退款」表示尚未完成实际退款。'],
    ['多久可以到账？','由商家人工处理，具体时效请在付款前确认。系统不会自动刷卡或保证即时到账。商家登记成功后会更新订单状态；页面可手动刷新进度。'],
  ];
  return heading('联系与帮助', '关于 GPT、Claude 充值，你可能想了解这些。') +
    `<div class="help-grid"><div class="panel">${faqs.map(([q,a], i) => `<details class="faq" ${i === 0 ? 'open' : ''}><summary>${esc(q)}</summary><p>${esc(a)}</p></details>`).join('')}</div><aside><div class="panel"><h3>联系商家</h3><p class="text-small">${esc(state.support)}</p><div class="notice green">请附上申请号或订单号，勿发送密码或银行卡资料。</div><a class="button secondary full" href="#orders">查看我的订单 →</a></div></aside></div>`;
}

function opsPage() {
  if (!state.user?.is_staff) return heading('运营工作台', '仅向已完成双因素验证的运营人员开放。') + loginPrompt();
  const d = state.ops;
  if (!d) return '<div class="loading">正在获取运营数据…</div>';
  const s = d.stats;
  const tabLabels = {queue:'充值履约', sales:'收款与发卡', products:'服务管理', audit:'操作日志'};
  let content = '';
  if (state.opsTab === 'queue') content = `<div class="filter-row"><div class="text-small">待处理 ${s.queued} · 充值中 ${s.processing} · 待退款 ${s.refund_pending}</div><select id="order-filter" aria-label="筛选充值订单"><option value="">全部订单</option>${['queued','processing','succeeded','refund_pending','refunded'].map(k => `<option value="${k}" ${state.orderFilter === k ? 'selected' : ''}>${labels[k]}</option>`).join('')}</select></div>${ordersTable(d.orders, true)}`;
  if (state.opsTab === 'sales') content = `<div class="notice">只在收款渠道确认真实到账后发卡。卡密将绑定购卡账号，明文仅显示一次，请私密交付；丢失后可重置未核销卡密。</div><div class="filter-row"><div class="text-small">待确认收款 ${s.unpaid} 笔</div><select id="purchase-filter" aria-label="筛选购卡申请"><option value="">全部申请</option>${['unpaid','issued','closed','refunded'].map(k => `<option value="${k}" ${state.purchaseFilter === k ? 'selected' : ''}>${labels[k]}</option>`).join('')}</select></div>${purchasesTable(d.purchases, true)}`;
  if (state.opsTab === 'products') content = `<div class="section-title"><h2>GPT / Claude 方案</h2><button class="button small" data-action="product-new">+ 添加方案</button></div><div class="panel table-panel"><div class="table-wrap"><table><thead><tr><th>方案 / 平台</th><th>人民币售价</th><th>状态</th><th>操作</th></tr></thead><tbody>${d.products.map(p => `<tr><td><strong>${esc(p.name)}</strong><small>${esc(p.platform)}</small></td><td>${p.sale_cents === null ? '未设置' : money(p.sale_cents)}</td><td><span class="badge ${p.active ? 'issued' : ''}">${p.active ? '已上架' : '未上架'}</span></td><td><button class="button secondary small" data-action="product-edit" data-id="${p.id}">配置方案</button></td></tr>`).join('')}</tbody></table>${d.products.length ? '' : empty('添加 GPT 或 Claude 方案', '确认可用方式与售价后再上架。')}</div></div>`;
  if (state.opsTab === 'audit') content = `<div class="panel"><div class="section-title"><h2>最近 20 条操作</h2><span class="text-small">不记录卡密与账户明文</span></div>${d.audit.map(a => `<div class="audit-entry"><div><strong>${esc(a.actor)}</strong> · ${esc(a.action)}<br><small class="mono">${esc(a.object_id)}</small></div><small>${esc(date(a.created_at))}</small></div>`).join('')}</div>`;
  return heading('运营后台', '管理 GPT 与 Claude 的收款、发卡和充值。后台验证有效期 15 分钟。') +
    `<div class="metrics ops-metrics">${metric('待处理充值', s.queued, '请核对账户后开始履约', '◷', '笔')}${metric('已完成订单收入', money(s.completed_sales_cents), '仅统计充值成功的订单')}${metric('已登记人民币成本', money(s.cost_cents), '含卡费与汇兑费用，请如实登记')}${metric('已完成订单毛利', money(s.profit_cents), '收入 − 已登记成本；非可用余额')}</div><div class="section-title"><div class="tabs">${Object.entries(tabLabels).map(([k,v]) => `<button class="tab ${state.opsTab === k ? 'active' : ''}" data-action="ops-tab" data-tab="${k}">${v}</button>`).join('')}</div><button class="sync-button" data-action="refresh">↻ 刷新</button></div>${content}`;
}

function updateUserArea() {
  const opsNav = $('#ops-nav');
  if (opsNav) opsNav.hidden = !state.user?.is_staff;
  $('#user-area').innerHTML = state.user ? `<div class="user-chip"><span title="${esc(state.user.username)}">${esc(state.user.username)}</span><button class="logout-button" data-action="logout">退出</button></div>` : `<button class="button secondary small" data-action="login">${loginLabel}</button>`;
}

async function render() {
  const sequence = ++renderSequence;
  const route = location.hash.slice(1) || 'home';
  state.route = ADMIN ? 'ops' : (['home','catalog','redeem','orders','help','ops'].includes(route) ? route : 'home');
  const titles = {home:'GPT / Claude 充值',catalog:'GPT / Claude 充值',redeem:'兑换卡密',orders:'我的订单',help:'联系与帮助',ops:'运营后台'};
  document.title = `${titles[state.route]} · AgentRecharge`;
  document.querySelectorAll('[data-nav]').forEach(el => el.classList.toggle('active', el.dataset.nav === (state.route === 'catalog' ? 'home' : state.route)));
  updateUserArea();
  try {
    if (state.user && state.route === 'orders') {
      const [orders, purchases] = await Promise.all([api(`orders?page=${state.ordersPage}`), api(`purchases?page=${state.purchasesPage}`)]);
      if (sequence !== renderSequence) return;
      state.orders = orders; state.purchases = purchases;
    }
    if (state.user?.is_staff && state.route === 'ops') {
      const query = new URLSearchParams({orders_page:state.opsOrdersPage, purchases_page:state.opsPurchasesPage, order_status:state.orderFilter, purchase_status:state.purchaseFilter});
      const ops = await api(`ops/dashboard?${query}`);
      if (sequence !== renderSequence) return;
      state.ops = ops;
    }
    if (sequence !== renderSequence) return;
    const pages = {home:homePage, catalog:catalogPage, redeem:redeemPage, orders:ordersPage, help:helpPage, ops:opsPage};
    $('#app').innerHTML = pages[state.route]();
  } catch (error) {
    if (sequence !== renderSequence) return;
    $('#app').innerHTML = `<div class="panel">${empty('暂时无法载入', error.message, '<button class="button" data-action="login">重新登录</button> <button class="button secondary" data-action="refresh">重试</button>')}</div>`;
  }
}

function modal(title, subtitle, content) {
  $('#modal-content').innerHTML = `<div class="modal-body"><div class="modal-heading"><div><h2 id="modal-title">${esc(title)}</h2><p>${esc(subtitle)}</p></div><button class="icon-button" type="button" data-action="modal-close" aria-label="关闭对话框">×</button></div>${content}</div>`;
  if (!$('#modal').open) $('#modal').showModal();
  requestAnimationFrame(() => $('input, button.button', $('#modal-content'))?.focus());
}

function closeModal() {
  if (voucherVisible && !$('#voucher-saved')?.checked) {
    toast('请先安全保存卡密，并勾选保存确认。', true);
    return;
  }
  voucherVisible = false;
  $('#modal').close();
  $('#modal-content').replaceChildren();
}

function authModal(register = false) {
  const adminEntry = ADMIN && !register;
  const totpField = '<label class="field"><span>动态验证码</span><input name="totp" inputmode="numeric" pattern="[0-9]{6}" maxlength="6" autocomplete="one-time-code" placeholder="验证器中的 6 位数字"></label>';
  const totpBlock = adminEntry ? totpField : `<details class="operator-login"><summary>管理员登录</summary>${totpField}</details>`;
  modal(register ? '开启你的充值旅程' : adminEntry ? '运营后台登录' : '欢迎回来',
    register ? '创建账号，领取属于你的专属卡密。' : adminEntry ? '请输入运营账号与动态验证码。' : '登录后兑换卡密、查看订单进度。',
    `<form id="auth-form" data-register="${register}"><label class="field"><span>用户名</span><input name="username" required minlength="3" maxlength="32" pattern="[A-Za-z0-9_.\-]{3,32}" autocomplete="username" placeholder="3–32 位英文、数字、_.-"></label><label class="field"><span>密码</span><input name="password" type="password" required minlength="${register ? 12 : 1}" maxlength="128" autocomplete="${register ? 'new-password' : 'current-password'}" placeholder="${register ? '至少 12 位，避免常用密码' : '输入密码'}"></label>${register ? '<p class="text-small">请妥善保管密码，忘记后需联系商家人工核实。</p>' : totpBlock}<div data-form-error></div><button class="button full" type="submit">${register ? '创建账号' : '登录'} →</button></form>${adminEntry ? '' : `<div class="auth-switch">${register ? '已经有账号？' : '还没有账号？'}<button data-action="${register ? 'login' : 'register'}">${register ? '去登录' : '注册一个'}</button></div>`}`);
}

function detailRows(rows) {
  return `<div class="detail-list">${rows.map(([k,v]) => `<div class="detail-row"><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`).join('')}</div>`;
}

function findPurchase(id) { return [...(state.ops?.purchases.items || []), ...(state.purchases?.items || [])].find(p => p.id === id); }
function findOrder(id) { return [...(state.ops?.orders.items || []), ...(state.orders?.items || [])].find(o => o.id === id); }
function inputField(label, name, placeholder, type = 'text', required = true) {
  return `<label class="field"><span>${esc(label)}</span><input name="${name}" type="${type}" ${required ? 'required' : ''} maxlength="120" autocomplete="off" placeholder="${esc(placeholder)}"></label>`;
}
function confirmBox(text) { return `<label class="checkbox"><input name="confirmed" type="checkbox" required><span>${esc(text)}</span></label>`; }

function productModal(p = {}) {
  modal(p.id ? '配置充值方案' : '添加充值方案', '只支持 GPT 与 Claude，确认方案、价格和开通方式后再上架。', `<form id="product-form" data-id="${p.id || ''}"><label class="field"><span>平台</span><select name="platform"><option value="GPT">GPT</option><option value="Claude">Claude</option></select></label>${inputField('方案名称','name','填写具体服务内容')}<label class="field"><span>方案说明</span><textarea name="description" required maxlength="240" placeholder="服务内容、处理时效与适用条件"></textarea></label>${inputField('人民币售价（元）','price','未确定可留空，设置后才能上架','text',false)}${inputField('账户标识名称','target_label','充值账户 ID / 邮箱')}<label class="field"><span>账户填写说明</span><textarea name="target_help" required maxlength="200" placeholder="仅说明必要的账户核对信息"></textarea></label><label class="checkbox"><input name="active" type="checkbox"><span>已核实方案与售价，立即上架</span></label><div data-form-error></div><button class="button full" type="submit">保存方案</button></form>`);
  const form = $('#product-form');
  for (const k of ['name','platform','description','target_label','target_help']) form.elements[k].value = p[k] || (k === 'platform' ? 'GPT' : k === 'target_label' ? '充值账户 ID / 邮箱' : k === 'target_help' ? '仅用于核对账户。请勿填写密码、Cookie 或 Token。' : '');
  form.elements.price.value = p.sale_cents ? (p.sale_cents / 100).toFixed(2) : '';
  form.elements.active.checked = !!p.active;
}

function purchaseModal(p) {
  if (!p) throw new Error('方案已更新，请刷新页面后重选。');
  if (!state.user) { state.pendingProductId = p.id; authModal(); return; }
  modal('确认充值方案', '申请不会扣款，请先联系商家确认开通方式。', detailRows([['服务',p.name],['应付人民币',money(p.sale_cents)],['购卡账号',state.user.username]]) + `<p class="text-small">${esc(p.description)}</p><details class="checkout-help"><summary>需要提供什么账户信息？</summary><p class="text-small">${esc(p.target_label)}：${esc(p.target_help)}</p></details><form id="buy-form" data-id="${p.id}"><div data-form-error></div><button class="button full" type="submit">确认方案，申请购卡 →</button></form>`);
}

async function clickAction(element) {
  const {action, id} = element.dataset;
  if (action === 'login' || action === 'register') { authModal(action === 'register'); return; }
  if (action === 'modal-close') { closeModal(); return; }
  if (action === 'logout') {
    await api('logout', {}); state.user = null; state.orders = null; state.purchases = null; state.ops = null;
    closeModal(); await render(); toast('已安全退出。'); return;
  }
  if (action === 'refresh') { state.products = (await api('catalog')).items; await render(); return; }
  if (action === 'service') {
    const service = aiServices.find(s => s.platform === element.dataset.platform);
    if (!service) return;
    const plans = state.products.filter(p => p.platform === service.platform);
    modal(service.name, plans.length ? '选一个适合你的方案。价格均为人民币。' : '方案与价格确认后再付款。', plans.length ? `<div class="plan-list">${plans.map(p => `<article class="plan-option"><div><h3>${esc(p.name)}</h3><p>${esc(p.description)}</p><strong>${money(p.sale_cents)}</strong></div><button class="button small" data-action="buy" data-id="${p.id}" aria-label="选择${esc(p.name)}">选择 →</button></article>`).join('')}</div>` : `<div class="contact-empty"><p>${service.caption} 充值方案准备中，暂不受理付款。</p><div class="notice green">${esc(state.support)}</div><p class="text-small">联系商家确认可用方案、人民币价格与预计处理时间。</p></div>`); return;
  }
  if (action === 'redeem-platform') {
    if (!aiServices.some(s => s.platform === element.dataset.platform)) return;
    state.redeemPlatform = element.dataset.platform;
    document.querySelectorAll('.service-choice').forEach(el => {
      const selected = el.dataset.platform === state.redeemPlatform;
      el.classList.toggle('selected', selected); el.setAttribute('aria-pressed', String(selected));
    });
    $('#redeem-form button[type="submit"]').textContent = `提交${state.redeemPlatform}充值 →`;
    const sessionInput = $('#session-input');
    const sessionHelp = $('#session-help');
    if (sessionInput) sessionInput.placeholder = state.redeemPlatform === 'GPT'
      ? '粘贴 __Secure-next-auth.session-token 的完整值' : '粘贴 sk-ant-sid01- 开头的 sessionKey';
    if (sessionHelp) sessionHelp.textContent = state.redeemPlatform === 'GPT'
      ? '登录 chatgpt.com → F12 → Application → Cookies → chatgpt.com → 复制 __Secure-next-auth.session-token 的值。'
      : '登录 claude.ai → F12 → Application → Cookies → claude.ai → 复制 sessionKey 的值（sk-ant-sid01- 开头）。';
    return;
  }
  if (action === 'orders-tab') { state.ordersTab = element.dataset.tab; await render(); return; }
  if (action === 'buy') {
    purchaseModal(state.products.find(p => p.id === id)); return;
  }
  if (action === 'page') {
    const mapping = {orders:'ordersPage', purchases:'purchasesPage', opsOrders:'opsOrdersPage', opsPurchases:'opsPurchasesPage'};
    state[mapping[element.dataset.kind]] = Number(element.dataset.page); await render(); return;
  }
  if (action === 'ops-tab') { state.opsTab = element.dataset.tab; await render(); return; }
  if (action === 'product-new') { productModal(); return; }
  if (action === 'product-edit') { productModal(state.ops.products.find(p => p.id === id)); return; }
  if (action === 'purchase-detail') {
    const p = findPurchase(id);
    modal('购卡申请详情', '联系商家时，请提供完整申请号。', detailRows([['申请号',p.id],['服务',p.product_name],['应付',money(p.sale_cents)],['状态',labels[p.status]],['申请时间',date(p.created_at)]]) + `<div class="notice">${p.status === 'unpaid' ? '请通过原联系渠道确认收款人和付款方式。商家核实到账后会私密交付卡密。' : p.status === 'issued' ? '卡密已发放，请通过原联系渠道领取；若丢失，可联系商家重置未核销卡密。' : '如有疑问，请联系商家。'}<br>${esc(state.support)}</div>`); return;
  }
  if (action === 'order-detail') {
    const o = findOrder(id);
    const operatorView = 'buyer' in o;
    const terminal = ['succeeded', 'refunded'].includes(o.status);
    const sessionRows = operatorView ? [['用户会话', o.has_session ? '已提供' : terminal ? '已擦除' : '未提供'],
      ...(o.session_exported_at ? [['会话导出时间', date(o.session_exported_at)]] : [])] : [];
    const sessionBlock = operatorView && o.has_session
      ? `<div class="notice green">用户已提供登录会话。下载会话文件后，在本机运行 <code>python3 scripts/open_session.py 会话文件.json</code>（优先通过 AdsPower 打开，失败时回退隔离 Chrome 窗口），核对页面右上角账号与订单账户一致后再付款。</div><a class="button full" href="/api/ops/orders/${esc(o.id)}/session" download>下载会话文件 →</a><p class="text-small">会话凭证加密存储；订单完成或退款后立即擦除，导出与打开均会记录审计。</p>`
      : (operatorView && terminal ? '<div class="notice">该订单已结束，会话凭证已擦除。</div>' : '');
    modal('充值订单详情', '人工履约，页面状态由商家核实后更新。', detailRows([['订单号',o.id],['服务',o.product_name],['充值账户',o.account],['金额',money(o.sale_cents)],['状态',labels[o.status]],['提交时间',date(o.created_at)],...sessionRows]) + sessionBlock + (o.note ? `<div class="notice">商家说明：${esc(o.note)}</div>` : '')); return;
  }
  if (action === 'issue') {
    const p = findPurchase(id);
    modal('核实到账，发放卡密', '请在真实收款渠道核对；系统无法核实银行或钱包的实际到账。', detailRows([['申请号',p.id],['绑定购买者',p.buyer],['服务',p.product_name],['应收金额',money(p.sale_cents)]]) + `<form id="issue-form" data-id="${id}">${inputField('收款流水号（至少 6 位）','payment_reference','填写真实到账流水，不能重复使用')}${inputField('实际收到人民币（元）','received','必须与应收金额完全一致')}${confirmBox('我已核实实际到账与付款人，确认发卡。卡密有效期 30 天，明文仅本次显示。')}<div data-form-error></div><button class="button full" type="submit">确认到账并生成卡密</button></form>`); return;
  }
  if (action === 'reissue') {
    const p = findPurchase(id);
    modal('重置未兑换卡密', '仅限未核销卡密，重置不延长有效期。', detailRows([['购买者',p.buyer],['服务',p.product_name]]) + `<form id="reissue-form" data-id="${id}">${confirmBox('我已核实购买者身份。旧卡密立即作废，新卡密仅显示一次。')}<div data-form-error></div><button class="button full" type="submit">作废旧卡密并生成新卡密</button></form>`); return;
  }
  if (action === 'close-purchase') {
    const p = findPurchase(id); const paid = p.status === 'issued';
    modal(paid ? '确认未兑换卡密已退款' : '关闭未付款申请', paid ? '本操作只登记线下退款，同时作废卡密。请先实际退款。' : '仅关闭申请，不执行任何资金操作。', detailRows([['购买者',p.buyer],['服务',p.product_name],['金额',money(p.sale_cents)]]) + `<form id="close-form" data-id="${id}">${paid ? inputField('真实退款流水号','reference','至少 6 位，不可重复') + confirmBox('已核实卡密未兑换，并已实际退回人民币款项。') : confirmBox('已与购买者确认无需继续此购卡申请。')}<div data-form-error></div><button class="button danger full" type="submit">${paid ? '登记退款并作废卡密' : '关闭申请'}</button></form>`); return;
  }
  if (action?.startsWith('order-')) {
    const o = findOrder(id); const op = action.slice(6);
    const titles = {start:'开始人工履约',complete:'确认充值完成',refund:'转入待退款',confirm_refund:'登记线下退款'};
    let fields = '';
    if (op === 'start') fields = '<div class="notice">开始后请在官方平台人工支付，先核对是否已有扣款。系统不会自动操作 U 卡。</div>' + confirmBox('已核对平台、方案和充值账户，准备进行人工履约。');
    if (op === 'complete') fields = inputField('实际人民币成本（元）','cost','包含汇兑、卡费等实际费用') + inputField('平台真实支付流水号','reference','至少 6 位，不可重复') + confirmBox('已核实真实扣款和充值成功，无需再次支付。');
    if (op === 'refund') fields = '<label class="field"><span>退款原因（用户可见）</span><textarea name="note" required minlength="3" maxlength="240" placeholder="例如：平台暂时无法充值，已确认未发生实际扣款。"></textarea></label>' + confirmBox('已核实实际扣款情况，确认停止履约并办理退款。');
    if (op === 'confirm_refund') fields = inputField('真实退款流水号','reference','至少 6 位，不可重复') + confirmBox('已在原收款渠道实际退款，确认登记为已退款。');
    modal(titles[op], '每次状态变更均会记录操作人，已完成订单不能重复履约。', detailRows([['订单号',o.id],['服务',o.product_name],['充值账户',o.account],['实收人民币',money(o.sale_cents)]]) + `<form id="transition-form" data-id="${id}" data-op="${op}" data-version="${o.version}">${fields}<div data-form-error></div><button class="button full" type="submit">确认${titles[op]}</button></form>`); return;
  }
  if (action === 'copy-code') {
    try {
      await Promise.race([navigator.clipboard.writeText($('#voucher-code').textContent),
        new Promise((_, reject) => setTimeout(() => reject(new Error('clipboard unavailable')), 2500))]);
      toast('已复制卡密，请通过私密渠道交付给购买者。');
    } catch {
      toast('浏览器未允许自动复制，请手动选中上方完整卡密复制。', true);
    }
  }
}

function parseCents(value) {
  if (!/^(0|[1-9]\d{0,6})(\.\d{1,2})?$/.test(value)) throw new Error('金额格式不正确，最多支持两位小数。');
  const [whole, decimal = ''] = value.split('.');
  return Number(whole) * 100 + Number(decimal.padEnd(2, '0'));
}

function showCode(result) {
  voucherVisible = true;
  modal('专属卡密已生成', '请立即复制，通过私密渠道交付给绑定购买者。', `<div class="notice">完整卡密仅本次显示。若意外丢失，可重置尚未核销的卡密，旧卡密会立即失效。</div><div class="voucher-output" id="voucher-code">${esc(result.code)}</div><button class="button full" data-action="copy-code">复制完整卡密</button><label class="checkbox"><input type="checkbox" id="voucher-saved"><span>我已安全保存卡密，了解关闭后无法再次查看原卡密。</span></label><button class="button secondary full" data-action="modal-close">保存完成，关闭</button><p class="text-small">卡密绑定购卡账号，不得分享给其他人。</p>`);
}

async function submitForm(form) {
  const data = Object.fromEntries(new FormData(form));
  if (form.id === 'auth-form') {
    const result = await api(form.dataset.register === 'true' ? 'register' : 'login', data);
    state.user = result.user; state.orders = null; state.purchases = null; state.ops = null;
    if (ADMIN && !result.user.is_staff) {
      // 管理员入口只接受运营账号；普通账号登录后立即退出，不暴露任何差异细节以外的信息。
      await api('logout', {}); state.user = null;
      throw new Error('该账号没有运营权限，请使用运营账号登录。');
    }
    state.ordersPage = 1; state.purchasesPage = 1;
    const pendingId = state.pendingProductId; state.pendingProductId = null;
    if (!pendingId || result.user.is_staff) closeModal();
    if (result.user.is_staff && !ADMIN) location.hash = 'ops';
    await render();
    if (pendingId && !result.user.is_staff) purchaseModal(state.products.find(p => p.id === pendingId));
    toast(ADMIN ? '已进入运营后台。' : '登录成功。');
  } else if (form.id === 'buy-form') {
    form.dataset.key ||= crypto.randomUUID();
    const result = await api('purchases', {product_id:form.dataset.id, request_key:form.dataset.key});
    state.ordersTab = 'purchases';
    modal('申请已提交', '请通过原联系渠道与商家确认付款方式。', detailRows([['申请号',result.purchase.id],['应付人民币',money(result.purchase.sale_cents)],['绑定账号',state.user.username]]) + `<div class="notice green">${esc(state.support)}<br>核实到账后，商家会私密交付卡密。</div><a class="button full" href="#orders" data-action="modal-close">查看购卡申请 →</a>`);
  } else if (form.id === 'redeem-form') {
    const session = data.session?.trim() || '';
    if (session && data.session_consent !== 'on') throw new Error('提供登录会话前，请先勾选同意条款。');
    const payload = {code:data.code, account:data.account, platform:state.redeemPlatform, acknowledged:true};
    if (session) { payload.session = session; payload.session_consent = true; }
    if (form.dataset.payload !== JSON.stringify(payload)) { form.dataset.payload = JSON.stringify(payload); form.dataset.key = crypto.randomUUID(); }
    const result = await api('redeem', {...payload, request_key:form.dataset.key});
    state.ordersTab = 'orders';
    modal('兑换成功，已进入处理队列', '商家将核对账户并人工充值，请耐心等待。', detailRows([['充值订单',result.order.id],['服务',result.order.product_name],['充值账户',result.order.account]]) + '<a class="button full" href="#orders" data-action="modal-close">查看订单进度 →</a>');
    form.reset();
  } else if (form.id === 'product-form') {
    await api('ops/products', {...data, id:form.dataset.id || undefined, sale_cents:data.price.trim() ? parseCents(data.price) : null, active:data.active === 'on'});
    state.products = (await api('catalog')).items; closeModal(); await render(); toast('服务已保存。');
  } else if (form.id === 'issue-form') {
    const result = await api(`ops/purchases/${form.dataset.id}/issue`, {payment_reference:data.payment_reference, received_cents:parseCents(data.received), confirmed:data.confirmed === 'on'});
    showCode(result); await render();
  } else if (form.id === 'reissue-form') {
    const result = await api(`ops/purchases/${form.dataset.id}/reissue`, {confirmed:data.confirmed === 'on'});
    showCode(result); await render();
  } else if (form.id === 'close-form') {
    await api(`ops/purchases/${form.dataset.id}/close`, {...data, confirmed:data.confirmed === 'on'});
    closeModal(); await render(); toast('已登记申请状态。');
  } else if (form.id === 'transition-form') {
    await api(`ops/orders/${form.dataset.id}/transition`, {action:form.dataset.op, version:Number(form.dataset.version), cost_cents:data.cost ? parseCents(data.cost) : undefined, reference:data.reference, note:data.note, confirmed:data.confirmed === 'on'});
    closeModal(); await render(); toast('订单进度已更新。');
  }
}

document.addEventListener('click', (event) => {
  const target = event.target.closest('[data-action]');
  if (!target || target.disabled) return;
  if (target.tagName === 'BUTTON') event.preventDefault();
  // Avoid duplicate network mutations on rapid clicks.
  target.disabled = true;
  Promise.resolve(clickAction(target)).catch(error => toast(error.message, true)).finally(() => { target.disabled = false; });
});
document.addEventListener('submit', (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  event.preventDefault();
  if (form.dataset.submitting === 'true') return;
  form.dataset.submitting = 'true';
  const submit = $('button[type="submit"]', form);
  if (submit) submit.disabled = true;
  const errors = $('[data-form-error]', form);
  if (errors) errors.replaceChildren();
  submitForm(form).catch(error => {
    if (errors?.isConnected) { const el = document.createElement('div'); el.className = 'notice error'; el.textContent = error.message; errors.append(el); }
    else toast(error.message, true);
  }).finally(() => { form.dataset.submitting = 'false'; if (submit) submit.disabled = false; });
});
document.addEventListener('change', (event) => {
  if (event.target.id === 'order-filter') { state.orderFilter = event.target.value; state.opsOrdersPage = 1; render(); }
  if (event.target.id === 'purchase-filter') { state.purchaseFilter = event.target.value; state.opsPurchasesPage = 1; render(); }
});
$('#modal').addEventListener('cancel', (event) => { event.preventDefault(); closeModal(); });
$('#modal').addEventListener('close', () => {
  // A login can immediately open the selected plan; don't clear that new dialog.
  if (!$('#modal').open && !voucherVisible) $('#modal-content').replaceChildren();
});
window.addEventListener('hashchange', render);

(async () => {
  try {
    const session = await api('session'); state.user = session.user; state.support = session.support;
    state.products = (await api('catalog')).items;
    await render();
  } catch (error) {
    $('#app').innerHTML = `<div class="panel">${empty('服务连接暂不可用', error.message, '<button class="button" data-action="refresh">重试连接</button>')}</div>`;
  }
})();
