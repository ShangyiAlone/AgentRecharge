'use strict';
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, char => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
  const money = cents => {
    if (cents === null || cents === undefined) return '—';
    return new Intl.NumberFormat('zh-CN', {style: 'currency', currency: 'PHP'}).format(cents / 100);
  };
  const when = value => value ? new Date(value).toLocaleString('zh-CN', {hour12: false}) : '—';
  const cardStates = {available: '可用', reserved: '已预留', used: '已使用', disabled: '已停用'};
  const redeemStates = {active: '未使用', redeemed: '已兑换', revoked: '已作废'};
  const orderStates = {
    queued: '待处理', processing: '充值中', succeeded: '已完成',
    refund_pending: '退款中', refunded: '已退款', closed: '已关闭',
  };

  const state = {
    csrf: document.querySelector('#agent-login-form [name="csrfmiddlewaretoken"]')?.value || '',
    agent: null, cards: [], redeem: [], orders: [],
  };
  const login = $('#agent-login');
  const app = $('#agent-app');
  const loginForm = $('#agent-login-form');
  const loginError = $('#agent-login-error');
  const modal = $('#agent-modal');
  const modalTitle = $('#agent-modal-title');
  const modalSub = $('#agent-modal-sub');
  const modalContent = $('#agent-modal-content');
  const cardStatus = $('#card-status');
  const redeemStatus = $('#redeem-status');

  async function api(path, data) {
    const response = await fetch(path, {
      method: data ? 'POST' : 'GET',
      cache: 'no-store',
      headers: data ? {'Content-Type': 'application/json', 'X-CSRFToken': state.csrf} : {},
      body: data ? JSON.stringify(data) : undefined,
    });
    const result = await response.json().catch(() => ({}));
    if (response.status === 401) showLogin();
    if (!response.ok) throw new Error(result.error || '操作失败。');
    return result;
  }

  function showLogin() {
    app.hidden = true;
    login.hidden = false;
    state.agent = null;
  }

  function showApp(agent) {
    state.agent = agent;
    login.hidden = true;
    app.hidden = false;
    $('#agent-welcome').textContent = `${agent.name} · @${agent.username}`;
  }

  function openModal(title, sub, html) {
    modalTitle.textContent = title;
    modalSub.textContent = sub || '';
    modalContent.innerHTML = html;
    if (!modal.open) modal.showModal();
  }

  function closeModal() {
    modal.close();
    modalContent.replaceChildren();
  }

  function badge(set, value) {
    return `<span class="badge ${esc(value)}">${esc(set[value] || value)}</span>`;
  }

  function metrics(target, pairs) {
    target.innerHTML = pairs.map(([label, value]) =>
      `<div><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join('');
  }

  function renderCards() {
    const rows = $('#card-rows');
    rows.replaceChildren();
    for (const card of state.cards) {
      const row = rows.insertRow();
      row.insertCell().innerHTML = `<strong>${esc(card.label)}</strong><small>${esc((card.brand || '').toUpperCase())} ···· ${esc(card.last4)} · ${esc(card.currency)}</small>`;
      row.insertCell().textContent = `${String(card.exp_month).padStart(2, '0')}/${card.exp_year}`;
      row.insertCell().textContent = card.billing_country || '—';
      row.insertCell().innerHTML = badge(cardStates, card.status);
      row.insertCell().textContent = when(card.used_at);
      const actions = row.insertCell();
      const add = (label, handler, secondary = true) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `button small ${secondary ? 'secondary' : ''}`;
        button.textContent = label;
        button.addEventListener('click', async () => {
          button.disabled = true;
          try { await handler(); }
          catch (error) { cardStatus.textContent = error.message; }
          finally { button.disabled = false; }
        });
        actions.append(button, document.createTextNode(' '));
      };
      if (card.has_number || card.has_cvv) add('查看', () => revealCard(card));
      if (card.status === 'available') {
        add('编辑', () => cardForm(card));
        add('停用', async () => {
          if (!confirm('停用这张卡？停用后不会用于新订单。')) return;
          await api(`/api/agent/cards/${card.id}/status`, {action: 'disable'});
          await loadCards();
        });
      }
      if (card.status === 'disabled') {
        add('启用', async () => {
          await api(`/api/agent/cards/${card.id}/status`, {action: 'enable'});
          await loadCards();
        });
      }
    }
    $('#card-table').hidden = !state.cards.length;
    $('#card-empty').hidden = Boolean(state.cards.length);
  }

  async function loadCards() {
    cardStatus.textContent = '';
    const result = await api('/api/agent/cards');
    state.cards = result.items;
    metrics($('#card-stats'), [
      ['总数', result.stats.total], ['可用', result.stats.available],
      ['已预留', result.stats.reserved], ['已使用', result.stats.used],
    ]);
    renderCards();
  }

  function cardForm(card) {
    const editing = Boolean(card);
    openModal(editing ? '编辑支付卡' : '添加支付卡',
      editing ? '只有未使用的卡可以修改；卡号和 CVV 留空表示保持不变。' : '卡号与 CVV 加密保存，列表只显示尾号。',
      `<form id="agent-card-form">
        <label class="field"><span>卡片名称</span><input name="label" required maxlength="60" value="${editing ? esc(card.label) : ''}" placeholder="例如 PH 虚拟卡 01"></label>
        <label class="field"><span>卡号${editing ? '（留空保持不变）' : ''}</span><input name="number" inputmode="numeric" autocomplete="off" maxlength="23" ${editing ? '' : 'required'} placeholder="1234 5678 9012 3456"></label>
        <div class="field-row">
          <label class="field"><span>有效期月</span><input name="exp_month" type="number" min="1" max="12" required value="${editing ? card.exp_month : ''}"></label>
          <label class="field"><span>有效期年</span><input name="exp_year" type="number" min="2024" max="2100" required value="${editing ? card.exp_year : ''}"></label>
          <label class="field"><span>CVV${editing ? '（留空保持）' : ''}</span><input name="cvv" inputmode="numeric" maxlength="4" autocomplete="off"></label>
        </div>
        <label class="field"><span>持卡人</span><input name="holder" maxlength="80" autocomplete="off"></label>
        <div class="field-row">
          <label class="field"><span>账单国家</span><input name="billing_country" maxlength="2" required placeholder="PH" value="${editing ? esc(card.billing_country) : 'PH'}"></label>
          <label class="field"><span>币种</span><input name="currency" maxlength="3" value="${editing ? esc(card.currency) : 'PHP'}"></label>
          <label class="field"><span>卡内余额（PHP）</span><input name="balance" type="number" min="0" step="0.01" value="${card && card.balance_cents != null ? (card.balance_cents / 100).toFixed(2) : ''}"></label>
        </div>
        <label class="field"><span>账单地址</span><input name="line1" maxlength="120" placeholder="街道地址"></label>
        <div class="field-row">
          <label class="field"><span>城市</span><input name="city" maxlength="80"></label>
          <label class="field"><span>州 / 省</span><input name="state" maxlength="80"></label>
          <label class="field"><span>邮编</span><input name="postal" maxlength="24"></label>
        </div>
        <label class="field"><span>备注</span><input name="note" maxlength="240" value="${editing ? esc(card.note) : ''}"></label>
        <p class="muted">账单国必须和订单会话国一致。一张卡只能用于一个订单。</p>
        <p data-error role="alert"></p>
        <button class="button full" type="submit">${editing ? '保存修改' : '添加支付卡'}</button>
      </form>`);
    $('#agent-card-form').dataset.id = editing ? card.id : '';
  }

  async function submitCard(form) {
    const raw = Object.fromEntries(new FormData(form));
    const editing = form.dataset.id;
    const error = $('[data-error]', form);
    const payload = {
      label: raw.label, exp_month: Number(raw.exp_month), exp_year: Number(raw.exp_year),
      holder: raw.holder, billing_country: raw.billing_country, currency: raw.currency,
      line1: raw.line1, city: raw.city, state: raw.state, postal: raw.postal, note: raw.note,
    };
    if (raw.number) payload.number = raw.number;
    if (raw.cvv) payload.cvv = raw.cvv;
    if (raw.balance !== '') payload.balance_cents = Math.round(Number(raw.balance) * 100);
    if (editing) {
      // 编辑时这些敏感字段没有回填；留空表示保持原值，避免误清空。
      if (!raw.holder) delete payload.holder;
      if (!raw.line1 && !raw.city && !raw.state && !raw.postal) {
        for (const key of ['line1', 'city', 'state', 'postal']) delete payload[key];
      }
    }
    try {
      await api(editing ? `/api/agent/cards/${editing}` : '/api/agent/cards', payload);
      closeModal();
      await loadCards();
    } catch (exception) {
      error.textContent = exception.message;
    }
  }

  async function revealCard(card) {
    const result = await api(`/api/agent/cards/${card.id}/reveal`, {});
    const value = result.card;
    const billing = value.billing || {};
    const address = [billing.line1, billing.line2, billing.city, billing.state, billing.postal]
      .filter(Boolean).join(', ');
    openModal('完整卡资料', '仅本次显示。请勿截图或转发。',
      `<div class="detail-list">
        <div class="detail-row"><span>卡号</span><strong><bdi dir="ltr">${esc(value.number || '—')}</bdi></strong></div>
        <div class="detail-row"><span>有效期</span><strong>${String(value.exp_month).padStart(2, '0')}/${value.exp_year}</strong></div>
        <div class="detail-row"><span>CVV</span><strong><bdi dir="ltr">${esc(value.cvv || '—')}</bdi></strong></div>
        <div class="detail-row"><span>持卡人</span><strong>${esc(value.holder || '—')}</strong></div>
        <div class="detail-row"><span>账单国</span><strong>${esc(value.billing_country || '—')}</strong></div>
        <div class="detail-row"><span>账单地址</span><strong>${esc(address || '—')}</strong></div>
      </div>
      <button class="button full" type="button" data-close-agent>关闭</button>`);
  }

  function renderRedeem() {
    const rows = $('#redeem-rows');
    rows.replaceChildren();
    for (const card of state.redeem) {
      const row = rows.insertRow();
      row.insertCell().textContent = card.plan;
      row.insertCell().textContent = money(card.face_cents);
      row.insertCell().innerHTML = `<bdi dir="ltr">···· ${esc(card.hint)}</bdi>`;
      row.insertCell().innerHTML = badge(redeemStates, card.status);
      row.insertCell().textContent = when(card.expires_at);
      const actions = row.insertCell();
      if (card.status === 'active') {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'button small danger';
        button.textContent = '作废';
        button.addEventListener('click', async () => {
          if (!confirm('确认作废这张未使用的卡密？客户将无法兑换。')) return;
          button.disabled = true;
          try {
            await api(`/api/agent/redeem-cards/${card.id}/revoke`, {});
            await loadRedeem();
          } catch (error) { redeemStatus.textContent = error.message; }
          finally { button.disabled = false; }
        });
        actions.append(button);
      }
    }
    $('#redeem-table').hidden = !state.redeem.length;
    $('#redeem-empty').hidden = Boolean(state.redeem.length);
  }

  function fillRedeemProducts(products) {
    const select = $('#redeem-plan');
    const previous = select.value;
    select.replaceChildren(new Option('选择 GPT 商品', ''));
    for (const product of products || []) {
      const option = new Option(`${product.name} · ${money(product.sale_cents)}`, product.name);
      option.dataset.cents = product.sale_cents;
      select.add(option);
    }
    const empty = !(products || []).length;
    if (empty) select.replaceChildren(new Option('暂无可生成的 GPT 商品，请联系管理员上架', ''));
    select.disabled = empty;
    $('#redeem-form [type="submit"]').disabled = empty;
    if (!empty && previous && [...select.options].some(option => option.value === previous)) {
      select.value = previous;
    }
  }

  async function loadRedeem() {
    redeemStatus.textContent = '';
    const result = await api('/api/agent/redeem-cards');
    state.redeem = result.items;
    fillRedeemProducts(result.products);
    metrics($('#redeem-stats'), [
      ['总数', result.stats.total], ['未使用', result.stats.unused],
      ['已兑换', result.stats.used], ['已作废', result.stats.revoked],
    ]);
    renderRedeem();
  }

  async function generateRedeem(form) {
    const raw = Object.fromEntries(new FormData(form));
    const error = $('#redeem-error');
    error.hidden = true;
    try {
      const result = await api('/api/agent/redeem-cards', {
        request_key: crypto.randomUUID(),
        plan: raw.plan,
        face_cents: Math.round(Number(raw.face) * 100),
        valid_days: Number(raw.valid_days),
      });
      openModal('卡密已生成', '只显示这一次，请立即复制发给客户。',
        `<div class="code-output" id="new-code">${esc(result.code)}</div>
         <div class="blog-editor-actions">
           <button class="button secondary" type="button" id="copy-code">复制卡密</button>
           <button class="button" type="button" data-close-agent>关闭</button>
         </div>`);
      $('#copy-code')?.addEventListener('click', async () => {
        try { await navigator.clipboard.writeText(result.code); redeemStatus.textContent = '卡密已复制。'; }
        catch { redeemStatus.textContent = '复制失败，请手动选中。'; }
      });
      form.reset();
      await loadRedeem();
    } catch (exception) {
      error.textContent = exception.message;
      error.hidden = false;
    }
  }

  function renderOrders() {
    const rows = $('#order-rows');
    rows.replaceChildren();
    for (const order of state.orders) {
      const row = rows.insertRow();
      row.insertCell().textContent = when(order.created_at);
      row.insertCell().textContent = order.plan;
      row.insertCell().textContent = money(order.face_cents);
      row.insertCell().textContent = order.email_masked;
      row.insertCell().innerHTML = badge(orderStates, order.status);
      row.insertCell().textContent = order.note || '—';
    }
    $('#order-table').hidden = !state.orders.length;
    $('#order-empty').hidden = Boolean(state.orders.length);
  }

  async function loadOrders() {
    const result = await api('/api/agent/orders');
    state.orders = result.items;
    metrics($('#order-stats'), [
      ['订单总数', result.stats.total], ['处理中', result.stats.queued],
      ['已完成', result.stats.succeeded], ['成交金额', money(result.stats.sales_cents)],
    ]);
    renderOrders();
  }

  async function loadAll() {
    await Promise.all([loadCards(), loadRedeem(), loadOrders()]);
  }

  loginForm.addEventListener('submit', async event => {
    event.preventDefault();
    loginError.hidden = true;
    const raw = Object.fromEntries(new FormData(loginForm));
    const button = loginForm.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      const response = await fetch('/api/agent/login', {
        method: 'POST',
        cache: 'no-store',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': state.csrf},
        body: JSON.stringify({username: raw.username, password: raw.password}),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.error || '登录失败。');
      state.csrf = result.csrf || state.csrf;
      showApp(result.agent);
      await loadAll();
    } catch (exception) {
      loginError.textContent = exception.message;
      loginError.hidden = false;
    } finally {
      button.disabled = false;
    }
  });

  $('#agent-logout').addEventListener('click', async () => {
    try { await api('/api/agent/logout', {}); } catch { /* ignore */ }
    location.reload();
  });

  document.querySelectorAll('.agent-tabs .tab').forEach(tab => {
    tab.addEventListener('click', () => {
      document.querySelectorAll('.agent-tabs .tab').forEach(item => item.classList.toggle('active', item === tab));
      document.querySelectorAll('.agent-panel').forEach(panel => {
        panel.hidden = panel.dataset.panel !== tab.dataset.tab;
      });
    });
  });

  $('#card-add').addEventListener('click', () => cardForm(null));
  $('#redeem-plan').addEventListener('change', event => {
    const cents = Number(event.target.selectedOptions[0]?.dataset.cents);
    if (cents > 0) $('#redeem-form [name="face"]').value = (cents / 100).toFixed(2);
  });
  $('#redeem-form').addEventListener('submit', event => {
    event.preventDefault();
    generateRedeem(event.target);
  });

  modal.addEventListener('click', event => {
    if (event.target === modal || event.target.closest('[data-close-agent]')) closeModal();
  });
  modalContent.addEventListener('submit', event => {
    if (event.target.id === 'agent-card-form') {
      event.preventDefault();
      submitCard(event.target);
    }
  });

  (async () => {
    try {
      const response = await fetch('/api/agent/session', {cache: 'no-store'});
      const result = await response.json();
      state.csrf = result.csrf || state.csrf;
      if (result.agent) {
        showApp(result.agent);
        await loadAll();
      } else {
        showLogin();
      }
    } catch {
      showLogin();
    }
  })();
})();
