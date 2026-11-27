'use strict';
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, char => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
  const money = (cents, currency = 'PHP') => {
    if (cents === null || cents === undefined) return '—';
    try {
      return new Intl.NumberFormat('zh-CN', {style: 'currency', currency}).format(cents / 100);
    } catch {
      return `${(cents / 100).toFixed(2)} ${currency}`;
    }
  };
  const when = value => value ? new Date(value).toLocaleString('zh-CN', {hour12: false}) : '—';
  const statusLabel = {available: '可用', reserved: '已预留', used: '已使用', disabled: '已停用'};

  const rows = $('#card-rows');
  const stats = $('#card-stats');
  const status = $('#card-status');
  const login = $('#card-login');
  const table = $('#card-table');
  const empty = $('#card-empty');
  const modal = $('#card-modal');
  const modalTitle = $('#card-modal-title');
  const modalSub = $('#card-modal-sub');
  const modalContent = $('#card-modal-content');
  let csrf = '';
  let cards = [];
  let orders = null;

  async function api(path, data) {
    const response = await fetch(path, {
      method: data ? 'POST' : 'GET',
      cache: 'no-store',
      headers: data ? {'Content-Type': 'application/json', 'X-CSRFToken': csrf} : {},
      body: data ? JSON.stringify(data) : undefined,
    });
    const result = await response.json().catch(() => ({}));
    if (response.status === 401 || response.status === 403) login.hidden = false;
    if (!response.ok) throw new Error(result.error || '操作失败。');
    return result;
  }

  function badge(card) {
    return `<span class="badge ${esc(card.status)}">${esc(statusLabel[card.status] || card.status)}</span>`;
  }

  function render() {
    rows.replaceChildren();
    for (const card of cards) {
      const row = rows.insertRow();
      row.insertCell().innerHTML = `<strong>${esc(card.label)}</strong><small>${esc(card.brand.toUpperCase())} ···· ${esc(card.last4)} · ${esc(card.currency)}${card.agent_name ? ' · 代理：' + esc(card.agent_name) : ''}</small>`;
      row.insertCell().textContent = `${String(card.exp_month).padStart(2, '0')}/${card.exp_year}`;
      row.insertCell().textContent = card.billing_country || '—';
      row.insertCell().innerHTML = badge(card);
      const orderCell = row.insertCell();
      orderCell.textContent = card.order_id ? card.order_id.slice(0, 8) : '—';
      if (card.used_account_masked) orderCell.innerHTML += `<small>${esc(card.used_account_masked)}</small>`;
      row.insertCell().textContent = when(card.used_at);
      const actions = row.insertCell();
      const add = (label, handler, secondary = true) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `button small ${secondary ? 'secondary' : ''}`;
        button.textContent = label;
        button.addEventListener('click', async () => {
          button.disabled = true;
          try { await handler(); } catch (error) { status.textContent = error.message; }
          finally { button.disabled = false; }
        });
        actions.append(button, document.createTextNode(' '));
      };
      if (card.has_number || card.has_cvv) add('查看', () => reveal(card));
      if (card.status === 'available') {
        add('编辑', () => cardForm(card));
        add('绑定订单', () => reserve(card));
        add('登记已用', () => use(card), false);
        add('停用', async () => { await api(`/api/ops/payment-cards/${card.id}/status`, {action: 'disable'}); await render(); });
      }
      if (card.status === 'reserved') {
        add('解除预留', async () => {
          if (!confirm('确认这张卡没有扣款？解除后可以用于其他订单。')) return;
          await api(`/api/ops/payment-cards/${card.id}/release`, {confirmed: true});
          await render();
        });
        add('登记已用', () => use(card), false);
      }
      if (card.status === 'disabled') {
        add('启用', async () => { await api(`/api/ops/payment-cards/${card.id}/status`, {action: 'enable'}); await render(); });
      }
    }
    table.hidden = !cards.length;
    empty.hidden = Boolean(cards.length);
  }

  async function load() {
    status.textContent = '';
    const result = await api('/api/ops/payment-cards');
    cards = result.items;
    stats.innerHTML = [
      ['总数', result.stats.total], ['可用', result.stats.available],
      ['已预留', result.stats.reserved], ['已使用', result.stats.used],
    ].map(([label, value]) => `<div><span>${label}</span><strong>${value}</strong></div>`).join('');
    render();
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

  async function openOrders() {
    if (orders) return orders;
    orders = (await api('/api/ops/payment-cards/orders')).items;
    return orders;
  }

  function orderOptions(list) {
    return `<option value="">选择订单</option>` + list.map(order => (
      `<option value="${esc(order.id)}">${esc(order.plan)} · ${esc(order.email_masked)} · ${esc(order.country || '未知国家')}${order.agent_name ? ' · 代理：' + esc(order.agent_name) : ''} · ${esc(order.id.slice(0, 8))}</option>`
    )).join('');
  }

  function cardForm(card) {
    const editing = Boolean(card);
    openModal(editing ? '编辑支付卡' : '添加支付卡',
      editing ? '只有未使用的卡可以修改。卡号或 CVV 留空表示保持不变。' : '卡号与 CVV 加密保存，列表中只显示尾号。',
      `<form id="card-form">
        <label class="field"><span>卡片名称</span><input name="label" required maxlength="60" value="${editing ? esc(card.label) : ''}" placeholder="例如 PH 虚拟卡 01"></label>
        <label class="field"><span>卡号${editing ? '（留空保持不变）' : ''}</span><input name="number" inputmode="numeric" autocomplete="off" maxlength="23" placeholder="1234 5678 9012 3456"></label>
        <div class="field-row">
          <label class="field"><span>有效期月</span><input name="exp_month" type="number" min="1" max="12" required value="${editing ? card.exp_month : ''}"></label>
          <label class="field"><span>有效期年</span><input name="exp_year" type="number" min="2024" max="2100" required value="${editing ? card.exp_year : ''}"></label>
          <label class="field"><span>CVV${editing ? '（留空保持）' : ''}</span><input name="cvv" inputmode="numeric" maxlength="4" autocomplete="off"></label>
        </div>
        <label class="field"><span>持卡人</span><input name="holder" maxlength="80" autocomplete="off"></label>
        <div class="field-row">
          <label class="field"><span>账单国家</span><input name="billing_country" maxlength="2" required placeholder="PH" value="${editing ? esc(card.billing_country) : ''}"></label>
          <label class="field"><span>币种</span><input name="currency" maxlength="3" value="${editing ? esc(card.currency) : 'PHP'}"></label>
          <label class="field"><span>卡内余额（元）</span><input name="balance" type="number" min="0" step="0.01" value="${card && card.balance_cents != null ? (card.balance_cents / 100).toFixed(2) : ''}"></label>
        </div>
        <label class="field"><span>账单地址</span><input name="line1" maxlength="120" placeholder="街道地址"></label>
        <div class="field-row">
          <label class="field"><span>城市</span><input name="city" maxlength="80"></label>
          <label class="field"><span>州 / 省</span><input name="state" maxlength="80"></label>
          <label class="field"><span>邮编</span><input name="postal" maxlength="24"></label>
        </div>
        <label class="field"><span>备注</span><input name="note" maxlength="240"></label>
        <p class="muted">同一张卡不能重复录入；账单国必须和订单会话国一致。</p>
        <p data-error role="alert"></p>
        <button class="button full" type="submit">${editing ? '保存修改' : '添加支付卡'}</button>
      </form>`);
    modalContent.querySelector('#card-form').dataset.id = editing ? card.id : '';
  }

  async function reveal(card) {
    const result = await api(`/api/ops/payment-cards/${card.id}/reveal`, {});
    const value = result.card;
    const billing = value.billing || {};
    const address = [billing.line1, billing.line2, billing.city, billing.state, billing.postal]
      .filter(Boolean).join(', ');
    openModal('完整卡资料', '仅本次显示。请勿截图、转发或写入聊天记录。', `
      <div class="detail-list">
        <div class="detail-row"><span>卡号</span><strong><bdi dir="ltr">${esc(value.number || '—')}</bdi></strong></div>
        <div class="detail-row"><span>有效期</span><strong>${String(value.exp_month).padStart(2, '0')}/${value.exp_year}</strong></div>
        <div class="detail-row"><span>CVV</span><strong><bdi dir="ltr">${esc(value.cvv || '—')}</bdi></strong></div>
        <div class="detail-row"><span>持卡人</span><strong>${esc(value.holder || '—')}</strong></div>
        <div class="detail-row"><span>账单国</span><strong>${esc(value.billing_country || '—')}</strong></div>
        <div class="detail-row"><span>账单地址</span><strong>${esc(address || '—')}</strong></div>
      </div>
      <div class="blog-editor-actions">
        <button class="button secondary" type="button" data-copy-card="${esc(value.number)}">复制卡号</button>
        <button class="button secondary" type="button" data-copy-card="${esc(value.cvv)}">复制 CVV</button>
        <button class="button" type="button" data-close-card>关闭</button>
      </div>`);
  }

  async function reserve(card) {
    const list = (await openOrders()).filter(order =>
      !order.has_card && (order.agent_id || null) === (card.agent_id || null));
    if (!list.length) { openModal('绑定订单', '暂无待处理订单。', '<p class="muted">没有可以绑定支付卡的订单。</p>'); return; }
    openModal('绑定订单', '预留后这张卡不会给其他订单使用；订单完成时会自动登记为已使用。',
      `<form id="reserve-form" data-id="${esc(card.id)}">
        <label class="field"><span>订单</span><select name="order_id" required>${orderOptions(list)}</select></label>
        <p data-error role="alert"></p>
        <button class="button full" type="submit">预留这张卡</button>
      </form>`);
  }

  async function use(card) {
    const list = card.status === 'reserved' ? [] : (await openOrders()).filter(order =>
      !order.has_card && (order.agent_id || null) === (card.agent_id || null));
    const localNow = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    openModal('登记支付卡已使用', '确认银行已真实扣款后再登记。登记后完整卡号与 CVV 会被擦除，只保留尾号和使用时间。',
      `<form id="use-form" data-id="${esc(card.id)}">
        ${card.status === 'reserved'
          ? `<p class="notice">已绑定订单 ${esc((card.order_id || '').slice(0, 8))}</p>`
          : `<label class="field"><span>订单</span><select name="order_id" required>${orderOptions(list)}</select></label>`}
        <div class="field-row">
          <label class="field"><span>实际扣款时间</span><input name="used_at" type="datetime-local" required value="${localNow}"></label>
          <label class="field"><span>扣款金额（${esc(card.currency)}）</span><input name="charged" type="number" min="0" step="0.01"></label>
        </div>
        <label class="field"><span>支付流水 / 参考号</span><input name="reference" maxlength="120" autocomplete="off"></label>
        <label class="checkbox"><input name="confirmed" type="checkbox" required><span>确认银行已扣款，且这张卡不能再用于其他订单。</span></label>
        <p data-error role="alert"></p>
        <button class="button full" type="submit">登记为已使用</button>
      </form>`);
  }

  async function submitCardForm(form) {
    const raw = Object.fromEntries(new FormData(form));
    const payload = {
      label: raw.label, exp_month: Number(raw.exp_month), exp_year: Number(raw.exp_year),
      holder: raw.holder, billing_country: raw.billing_country, currency: raw.currency,
      line1: raw.line1, city: raw.city, state: raw.state, postal: raw.postal, note: raw.note,
      balance_cents: raw.balance === '' ? null : Math.round(Number(raw.balance) * 100),
    };
    if (raw.number) payload.number = raw.number;
    if (raw.cvv) payload.cvv = raw.cvv;
    if (form.dataset.id) {
      // 编辑时留空表示保持原值，避免把未回填的地址和持卡人清空。
      if (!raw.holder) delete payload.holder;
      if (!raw.line1 && !raw.city && !raw.state && !raw.postal) {
        for (const key of ['line1', 'city', 'state', 'postal']) delete payload[key];
      }
    }
    if (!payload.number && !form.dataset.id) throw new Error('请填写完整卡号。');
    if (form.dataset.id) await api(`/api/ops/payment-cards/${form.dataset.id}`, payload);
    else await api('/api/ops/payment-cards', payload);
    closeModal();
    await load();
  }

  modal.addEventListener('click', event => {
    const close = event.target.closest('[data-close-card]');
    if (close) { closeModal(); return; }
    const copy = event.target.closest('[data-copy-card]');
    if (copy) {
      navigator.clipboard.writeText(copy.dataset.copyCard)
        .then(() => { status.textContent = '已复制。'; })
        .catch(() => { status.textContent = '复制失败，请手动选中。'; });
    }
  });

  modalContent.addEventListener('submit', async event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    event.preventDefault();
    const errorBox = $('[data-error]', form);
    if (errorBox) errorBox.textContent = '';
    const button = $('[type="submit"]', form);
    if (button) button.disabled = true;
    try {
      const data = Object.fromEntries(new FormData(form));
      if (form.id === 'card-form') await submitCardForm(form);
      if (form.id === 'reserve-form') {
        await api(`/api/ops/payment-cards/${form.dataset.id}/reserve`, {order_id: data.order_id});
        closeModal(); orders = null; await load();
      }
      if (form.id === 'use-form') {
        await api(`/api/ops/payment-cards/${form.dataset.id}/use`, {
          order_id: data.order_id || undefined,
          used_at: data.used_at ? new Date(data.used_at).toISOString() : undefined,
          charged_cents: data.charged === '' ? undefined : Math.round(Number(data.charged) * 100),
          reference: data.reference || '',
          confirmed: data.confirmed === 'on',
        });
        closeModal(); orders = null; await load();
      }
    } catch (error) {
      if (errorBox) errorBox.textContent = error.message;
      else status.textContent = error.message;
    } finally {
      if (button) button.disabled = false;
    }
  });

  $('#card-add').addEventListener('click', () => cardForm(null));
  $('#card-refresh').addEventListener('click', () => load().catch(error => { status.textContent = error.message; }));
  login.addEventListener('click', () => { location.href = '/admin'; });
  api('/api/session').then(session => { csrf = session.csrf; return load(); })
    .catch(error => { status.textContent = error.message; });
})();
