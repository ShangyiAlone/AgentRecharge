'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const product = $('usdt-checkout').dataset.product;
  const quote = $('usdt-quote');
  const confirm = $('usdt-confirm');
  const message = $('usdt-message');
  const storageKey = 'usdt-order:' + product;
  const states = {
    awaiting: '等待付款。',
    expired: '转账时间已结束。已付款的订单仍可提交交易哈希。',
    checking: '正在核对链上交易。你可以离开此页面。',
    mismatch: '交易未通过核对。请检查交易哈希或联系客服。',
    mail_pending: '已确认到账，正在发送卡密邮件。',
    mail_review: '已确认到账，邮件发送异常。请提供订单编号联系客服。',
    sent: '发信服务已接收卡密邮件，请检查收件箱。',
    paid: '已确认付款，等待商家发货。',
    shipped: '商品已发货，请查看物流信息。',
    test_paid: '测试付款已确认，不会实际发货。',
  };
  let csrf;
  let order;
  let amount;
  let timer;

  async function api(path, data) {
    const response = await fetch(path, {
      method: data === undefined ? 'GET' : 'POST',
      cache: 'no-store',
      headers: data === undefined ? {} : {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
      body: data === undefined ? undefined : JSON.stringify(data),
      signal: AbortSignal.timeout(15000),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || '请求失败。');
    return result;
  }

  function show(result) {
    order = result.id;
    amount = result.amount;
    try { sessionStorage.setItem(storageKey, order); } catch {}
    quote.hidden = true;
    $('usdt-order').hidden = false;
    $('usdt-network').textContent = result.network;
    $('usdt-amount').textContent = amount + ' USDT';
    $('usdt-id').textContent = result.id;
    $('usdt-email').textContent = result.email || '';
    $('usdt-email-row').hidden = !result.email;
    $('usdt-tracking-row').hidden = !result.tracking_number;
    $('usdt-tracking').textContent = [result.carrier, result.tracking_number].filter(Boolean).join(' · ');
    $('usdt-expiry').textContent = new Date(result.expires_at).toLocaleString(I18N.locale);
    $('usdt-address').value = result.address;
    $('usdt-contract').value = result.contract;
    const qr = $('usdt-qr');
    $('usdt-scan').hidden = $('usdt-scan-help').hidden = !result.address_qr;
    if (result.address_qr && qr.getAttribute('src') !== result.address_qr) qr.src = result.address_qr;
    if (!result.address_qr) qr.removeAttribute('src');
    message.textContent = I18N.t(states[result.status]);
    confirm.hidden = !['awaiting', 'expired', 'mismatch', 'checking'].includes(result.status);
    $('usdt-order-actions').hidden = !['expired', 'mismatch', 'sent', 'shipped', 'test_paid'].includes(result.status);
    if (result.address_qr || ['awaiting', 'checking', 'mail_pending', 'paid'].includes(result.status)) schedule();
  }

  function schedule() {
    clearTimeout(timer);
    const current = order;
    timer = setTimeout(async () => {
      try {
        const result = await api('/api/usdt/orders/' + current);
        if (current === order) show(result);
      } catch {
        if (current === order) schedule();
      }
    }, 10000);
  }

  function bind(form, path) {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const button = event.submitter;
      button.disabled = true;
      clearTimeout(timer);
      try {
        show(await api(path(), Object.fromEntries(new FormData(form))));
      } catch (error) {
        message.textContent = I18N.t(error.message);
      } finally {
        button.disabled = false;
      }
    });
  }

  $('usdt-new-order').addEventListener('click', () => {
    clearTimeout(timer);
    order = null;
    try { sessionStorage.removeItem(storageKey); } catch {}
    $('usdt-order').hidden = true;
    confirm.reset();
    quote.reset();
    quote.hidden = false;
    message.textContent = '';
    $('usdt-copy-status').textContent = '';
  });

  function bindCopy(button, value) {
    $(button).addEventListener('click', async () => {
      const feedback = $('usdt-copy-status');
      try {
        await navigator.clipboard.writeText(value());
        feedback.textContent = I18N.t('已复制。');
      } catch {
        feedback.textContent = I18N.t('复制失败，请手动复制。');
      }
    });
  }
  bindCopy('usdt-copy-amount', () => amount);
  bindCopy('usdt-copy-address', () => $('usdt-address').value);

  api('/api/session').then(async session => {
    csrf = session.csrf;
    bind(quote, () => '/api/usdt/products/' + product);
    bind(confirm, () => '/api/usdt/orders/' + order);
    let saved;
    try { saved = sessionStorage.getItem(storageKey); } catch {}
    if (saved && /^[0-9a-f-]{36}$/.test(saved)) show(await api('/api/usdt/orders/' + saved));
  }).catch(error => { message.textContent = I18N.t(error.message); });
})();
