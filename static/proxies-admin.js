'use strict';
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, char => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
  const when = value => value ? new Date(value).toLocaleString('zh-CN', {hour12: false}) : '—';
  const statusLabel = {active: '可用', paused: '已暂停'};

  const rows = $('#proxy-rows');
  const stats = $('#proxy-stats');
  const status = $('#proxy-status');
  const login = $('#proxy-login');
  const table = $('#proxy-table');
  const empty = $('#proxy-empty');
  const modal = $('#proxy-modal');
  const modalTitle = $('#proxy-modal-title');
  const modalSub = $('#proxy-modal-sub');
  const modalContent = $('#proxy-modal-content');
  let csrf = '';
  let proxies = [];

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

  function render() {
    rows.replaceChildren();
    for (const proxy of proxies) {
      const row = rows.insertRow();
      row.insertCell().innerHTML = `<strong>${esc(proxy.label)}</strong><small>${esc(proxy.provider || '')}</small>`;
      row.insertCell().innerHTML = `<bdi dir="ltr">${esc(proxy.protocol)}://${esc(proxy.host)}:${proxy.port}</bdi>${proxy.has_auth ? '<small>需要账号</small>' : ''}`;
      row.insertCell().textContent = [proxy.country, proxy.city].filter(Boolean).join(' / ') || '—';
      const stateCell = row.insertCell();
      stateCell.innerHTML = `<span class="badge ${proxy.status === 'active' ? 'active' : 'closed'}">${esc(statusLabel[proxy.status] || proxy.status)}</span>`;
      row.insertCell().textContent = `${proxy.active_leases} / ${proxy.max_concurrency}`;
      const check = row.insertCell();
      check.textContent = when(proxy.last_checked_at);
      if (proxy.last_check_message) {
        check.innerHTML += `<small class="${proxy.last_check_ok ? '' : 'profit-negative'}">${esc(proxy.last_check_message)}${proxy.latency_ms != null ? ` · ${proxy.latency_ms}ms` : ''}</small>`;
      }
      const actions = row.insertCell();
      const add = (label, handler, secondary = true) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `button small ${secondary ? 'secondary' : ''}`;
        button.textContent = label;
        button.addEventListener('click', async () => {
          button.disabled = true;
          status.textContent = label === '检测' ? '正在检测出口连通性…' : '';
          try { await handler(); } catch (error) { status.textContent = error.message; }
          finally { button.disabled = false; }
        });
        actions.append(button, document.createTextNode(' '));
      };
      add('检测', async () => {
        const result = await api(`/api/ops/proxies/${proxy.id}/check`, {});
        status.textContent = result.proxy.last_check_message || '检测完成。';
        await load();
      });
      add('编辑', () => proxyForm(proxy));
      if (proxy.status === 'active') {
        add('暂停', async () => { await api(`/api/ops/proxies/${proxy.id}/status`, {action: 'pause'}); await load(); });
      } else {
        add('启用', async () => { await api(`/api/ops/proxies/${proxy.id}/status`, {action: 'activate'}); await load(); });
      }
    }
    table.hidden = !proxies.length;
    empty.hidden = Boolean(proxies.length);
  }

  async function load() {
    const result = await api('/api/ops/proxies');
    proxies = result.items;
    stats.innerHTML = [
      ['总数', result.stats.total], ['可用', result.stats.active], ['已暂停', result.stats.paused],
      ['覆盖国家', result.stats.countries.length ? result.stats.countries.join(' / ') : '—'],
    ].map(([label, value]) => `<div><span>${label}</span><strong>${esc(value)}</strong></div>`).join('');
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

  function proxyForm(proxy) {
    const editing = Boolean(proxy);
    openModal(editing ? '编辑出口 IP' : '添加出口 IP',
      editing ? '密码留空表示保持不变。' : 'HTTP/HTTPS 支持账号密码鉴权；SOCKS5 仅支持无密码。',
      `<form id="proxy-form">
        <label class="field"><span>名称</span><input name="label" required maxlength="60" value="${editing ? esc(proxy.label) : ''}" placeholder="例如 PH 住宅 01"></label>
        <div class="field-row">
          <label class="field"><span>协议</span><select name="protocol">
            ${['http', 'https', 'socks5'].map(value => `<option value="${value}" ${editing && proxy.protocol === value ? 'selected' : ''}>${value.toUpperCase()}</option>`).join('')}
          </select></label>
          <label class="field"><span>主机</span><input name="host" required maxlength="120" value="${editing ? esc(proxy.host) : ''}" placeholder="proxy.example.com"></label>
          <label class="field"><span>端口</span><input name="port" type="number" min="1" max="65535" required value="${editing ? proxy.port : ''}"></label>
        </div>
        <div class="field-row">
          <label class="field"><span>账号</span><input name="username" maxlength="200" autocomplete="off" value=""></label>
          <label class="field"><span>密码${editing ? '（留空保持）' : ''}</span><input name="password" type="password" maxlength="200" autocomplete="new-password"></label>
        </div>
        <div class="field-row">
          <label class="field"><span>国家</span><input name="country" maxlength="2" required value="${editing ? esc(proxy.country) : ''}" placeholder="PH"></label>
          <label class="field"><span>城市</span><input name="city" maxlength="60" value="${editing ? esc(proxy.city) : ''}"></label>
          <label class="field"><span>同时订单数</span><input name="max_concurrency" type="number" min="1" max="10" required value="${editing ? proxy.max_concurrency : 1}"></label>
        </div>
        <label class="field"><span>服务商</span><input name="provider" maxlength="60" value="${editing ? esc(proxy.provider) : ''}"></label>
        <label class="field"><span>备注</span><input name="note" maxlength="240" value="${editing ? esc(proxy.note) : ''}"></label>
        <p class="muted">订单账单国必须与会话国一致，所以请按国家维护出口 IP。检测由服务器发起，只做出口连通性验证。</p>
        <p data-error role="alert"></p>
        <button class="button full" type="submit">${editing ? '保存修改' : '添加出口 IP'}</button>
      </form>`);
    modalContent.querySelector('#proxy-form').dataset.id = editing ? proxy.id : '';
  }

  async function submitProxyForm(form) {
    const raw = Object.fromEntries(new FormData(form));
    const payload = {
      label: raw.label, protocol: raw.protocol, host: raw.host, port: Number(raw.port),
      country: raw.country, city: raw.city, provider: raw.provider,
      max_concurrency: Number(raw.max_concurrency), note: raw.note,
    };
    if (raw.username) payload.username = raw.username;
    if (raw.password) payload.password = raw.password;
    if (form.dataset.id) await api(`/api/ops/proxies/${form.dataset.id}`, payload);
    else await api('/api/ops/proxies', payload);
    closeModal();
    await load();
  }

  modal.addEventListener('click', event => {
    if (event.target.closest('[data-close-proxy]')) closeModal();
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
      await submitProxyForm(form);
    } catch (error) {
      if (errorBox) errorBox.textContent = error.message;
      else status.textContent = error.message;
    } finally {
      if (button) button.disabled = false;
    }
  });

  $('#proxy-add').addEventListener('click', () => proxyForm(null));
  $('#proxy-refresh').addEventListener('click', () => load().catch(error => { status.textContent = error.message; }));
  login.addEventListener('click', () => { location.href = '/admin'; });
  api('/api/session').then(session => { csrf = session.csrf; return load(); })
    .catch(error => { status.textContent = error.message; });
})();
