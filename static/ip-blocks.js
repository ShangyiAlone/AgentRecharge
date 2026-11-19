'use strict';
(() => {
  const form = document.getElementById('ip-form');
  const rows = document.getElementById('ip-rows');
  const status = document.getElementById('ip-status');
  const login = document.getElementById('ip-login');
  const table = document.getElementById('ip-table');
  const empty = document.getElementById('ip-empty');
  let csrf;
  async function api(path, data) {
    const response = await fetch(path, {
      method: data ? 'POST' : 'GET',
      cache: 'no-store',
      headers: data ? {'Content-Type': 'application/json', 'X-CSRFToken': csrf} : {},
      body: data ? JSON.stringify(data) : undefined,
    });
    const result = await response.json();
    if (response.status === 401 || response.status === 403) {
      login.hidden = false;
      form.hidden = table.hidden = empty.hidden = true;
    }
    if (!response.ok) throw new Error(result.error || '操作失败。');
    return result;
  }
  async function render() {
    const {items} = await api('/api/ops/ip-blocks');
    rows.replaceChildren();
    for (const entry of items) {
      const row = rows.insertRow();
      row.insertCell().textContent = entry.address;
      row.insertCell().textContent = entry.reason;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'button small secondary';
      button.dataset.i18n = '解除封禁';
      button.textContent = I18N.t('解除封禁');
      button.addEventListener('click', () => change(button, {action: 'unblock', address: entry.address}));
      row.insertCell().append(button);
    }
    table.hidden = !items.length;
    empty.hidden = Boolean(items.length);
    form.hidden = false;
  }
  async function change(button, data) {
    button.disabled = true;
    status.textContent = '';
    try {
      await api('/api/ops/ip-blocks', data);
      if (data.action === 'block') form.reset();
      await render();
      status.textContent = I18N.t('已保存。');
    } catch (error) {
      status.textContent = I18N.t(error.message);
    } finally {
      button.disabled = false;
    }
  }
  form.addEventListener('submit', event => {
    event.preventDefault();
    change(event.submitter, {action: 'block', ...Object.fromEntries(new FormData(form))});
  });
  api('/api/session').then(session => { csrf = session.csrf; return render(); })
    .catch(error => { status.textContent = I18N.t(error.message); });
})();
