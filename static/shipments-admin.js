'use strict';
(() => {
  const $ = id => document.getElementById(id);
  let csrf = '', orders = [], selected, saving = false;
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  async function api(path, body) {
    const response = await fetch(path, {method: body === undefined ? 'GET' : 'POST', cache: 'no-store',
      headers: body === undefined ? {} : {'Content-Type':'application/json', 'X-CSRFToken':csrf},
      body: body === undefined ? undefined : JSON.stringify(body), signal: AbortSignal.timeout(20000)});
    const data = await response.json();
    if (!response.ok) {
      if ([401,403].includes(response.status)) { $('shipment-login').hidden = false; $('shipment-orders').replaceChildren(); }
      throw Error(data.error || '请求失败。');
    }
    return data;
  }
  async function load() {
    $('shipment-message').textContent = '';
    const session = await api('/api/session');
    csrf = session.csrf;
    orders = (await api('/api/ops/shipments')).items;
    $('shipment-login').hidden = true;
    $('shipment-orders').innerHTML = orders.map(order => `<section class="table-panel shipment-card">
      <h2>${escape(order.product_name)}</h2><p>${escape(order.id)}</p>
      <p>${escape(order.amount)} USDT · ${escape(order.network)} · ${order.test_only ? '测试订单，不发货' : order.shipped_at ? '已发货' : '已付款，待发货'}</p>
      <p>${escape(order.shipping.recipient_name)} · ${escape(order.shipping.recipient_phone)}</p>
      <p>${escape(order.shipping.shipping_address)}</p>
      ${order.shipped_at ? `<p>${escape(order.carrier)} · ${escape(order.tracking_number)}</p>` : order.test_only ? '' : `<button class="button small" data-ship="${escape(order.id)}" type="button">登记发货</button>`}
    </section>`).join('') || '<p>暂无已付款的实物订单。</p>';
  }
  $('shipment-orders').addEventListener('click', event => {
    const button = event.target.closest('[data-ship]');
    if (!button) return;
    selected = orders.find(order => order.id === button.dataset.ship);
    $('shipment-form').reset(); $('shipment-error').textContent = '';
    $('shipment-product').textContent = selected.product_name;
    $('shipment-dialog').showModal(); I18N.lock(true);
  });
  $('shipment-dialog').addEventListener('close', () => I18N.lock(false));
  $('shipment-dialog').addEventListener('cancel', event => { if (saving) event.preventDefault(); });
  $('shipment-cancel').addEventListener('click', () => { if (!saving) $('shipment-dialog').close(); });
  $('shipment-form').addEventListener('submit', async event => {
    event.preventDefault(); if (saving) return;
    saving = true; $('shipment-save').disabled = true; $('shipment-error').textContent = '';
    try {
      await api('/api/ops/shipments/' + selected.id + '/ship', Object.fromEntries(new FormData(event.target)));
      $('shipment-dialog').close(); await load();
    } catch (error) { $('shipment-error').textContent = error.message; }
    finally { saving = false; $('shipment-save').disabled = false; }
  });
  $('refresh-shipments').addEventListener('click', () => load().catch(error => { $('shipment-message').textContent = error.message; }));
  load().catch(error => { $('shipment-message').textContent = error.message; });
})();
