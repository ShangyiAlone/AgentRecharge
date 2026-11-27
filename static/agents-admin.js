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
  const statusLabel = {active: '正常', suspended: '已停用'};

  const rows = $('#agent-rows');
  const stats = $('#agent-stats');
  const status = $('#agent-status');
  const login = $('#agent-login');
  const table = $('#agent-table');
  const empty = $('#agent-empty');
  const inviteRows = $('#invite-rows');
  const inviteEmpty = $('#invite-empty');
  const modal = $('#agent-modal');
  const modalTitle = $('#agent-modal-title');
  const modalSub = $('#agent-modal-sub');
  const modalContent = $('#agent-modal-content');
  let csrf = '';
  let agents = [];
  let invites = [];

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

  function badge(agent) {
    return `<span class="badge ${agent.status === 'active' ? 'active' : 'revoked'}">${esc(statusLabel[agent.status] || agent.status)}</span>`;
  }

  function render() {
    rows.replaceChildren();
    for (const agent of agents) {
      const row = rows.insertRow();
      row.insertCell().innerHTML = `<strong>${esc(agent.name)}</strong><small>@${esc(agent.username)}</small>`;
      row.insertCell().textContent = agent.contact || '—';
      row.insertCell().innerHTML = badge(agent);
      row.insertCell().textContent = agent.payment_cards;
      row.insertCell().textContent = agent.unused_cards;
      row.insertCell().textContent = agent.orders;
      row.insertCell().textContent = money(agent.sales_cents);
      const actions = row.insertCell();
      const button = document.createElement('button');
      button.type = 'button';
      button.className = `button small ${agent.status === 'active' ? 'secondary' : ''}`;
      button.textContent = agent.status === 'active' ? '停用' : '启用';
      button.addEventListener('click', async () => {
        const action = agent.status === 'active' ? 'suspend' : 'activate';
        if (action === 'suspend' && !confirm(`停用代理「${agent.name}」？停用后无法登录，已有卡密仍可由客户兑换。`)) return;
        button.disabled = true;
        try {
          await api(`/api/ops/agents/${agent.id}/status`, {action});
          await load();
        } catch (error) { status.textContent = error.message; }
        finally { button.disabled = false; }
      });
      actions.append(button);
    }
    table.hidden = !agents.length;
    empty.hidden = Boolean(agents.length);

    inviteRows.replaceChildren();
    for (const invite of invites) {
      const row = inviteRows.insertRow();
      row.insertCell().textContent = invite.label || '—';
      row.insertCell().textContent = invite.created_by;
      row.insertCell().textContent = when(invite.created_at);
      row.insertCell().textContent = when(invite.expires_at);
      row.insertCell().innerHTML = invite.expired
        ? '<span class="badge revoked">已过期</span>'
        : '<span class="badge active">待使用</span>';
    }
    inviteEmpty.hidden = Boolean(invites.length);
  }

  async function load() {
    status.textContent = '';
    const [agentData, inviteData] = await Promise.all([
      api('/api/ops/agents'), api('/api/ops/agents/invites'),
    ]);
    agents = agentData.items;
    invites = inviteData.items;
    stats.innerHTML = [
      ['代理总数', agentData.stats.total], ['正常', agentData.stats.active],
      ['已停用', agentData.stats.suspended], ['待用邀请码', agentData.stats.invites],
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

  function inviteForm() {
    openModal('生成代理邀请码', '邀请码只显示一次。经销商打开链接后设置自己的账号密码。',
      `<form id="invite-form">
        <label class="field"><span>备注（选填）</span><input name="label" maxlength="60" placeholder="例如 马尼拉张先生"></label>
        <label class="field"><span>有效期（天）</span><input name="valid_days" type="number" min="1" max="90" value="14" required></label>
        <p data-error role="alert"></p>
        <button class="button full" type="submit">生成邀请码</button>
      </form>`);
  }

  async function submitInvite(form) {
    const raw = Object.fromEntries(new FormData(form));
    const error = $('[data-error]', form);
    try {
      const result = await api('/api/ops/agents/invites', {
        label: raw.label, valid_days: Number(raw.valid_days),
      });
      const path = result.invite.path;
      const url = `${location.origin}${path}`;
      openModal('邀请码已生成', '只显示这一次。请通过私聊发给经销商。', `
        <p class="muted">有效期至 ${esc(when(result.invite.expires_at))}</p>
        <div class="code-output" id="invite-link">${esc(url)}</div>
        <div class="blog-editor-actions">
          <button class="button secondary" type="button" id="copy-invite">复制邀请链接</button>
          <button class="button" type="button" data-close-agent>关闭</button>
        </div>`);
      $('#copy-invite')?.addEventListener('click', async () => {
        try { await navigator.clipboard.writeText(url); status.textContent = '邀请链接已复制。'; }
        catch { status.textContent = '复制失败，请手动选中链接。'; }
      });
      await load();
    } catch (exception) {
      error.textContent = exception.message;
    }
  }

  modal.addEventListener('click', event => {
    if (event.target.closest('[data-close-agent]')) closeModal();
  });
  $('#agent-invite').addEventListener('click', inviteForm);
  $('#agent-refresh').addEventListener('click', () => load().catch(error => { status.textContent = error.message; }));
  modalContent.addEventListener('submit', event => {
    if (event.target.id === 'invite-form') {
      event.preventDefault();
      submitInvite(event.target);
    }
  });

  // Load the CSRF token from the operator session endpoint.
  fetch('/api/session', {cache: 'no-store'})
    .then(response => response.json())
    .then(result => {
      csrf = result.csrf || '';
      if (!result.operator) { login.hidden = false; return; }
      return load();
    })
    .catch(error => { status.textContent = error.message; });
})();
