'use strict';
// 后台通用外壳：语言切换、管理员身份与退出、侧边栏显隐。
// 独立后台页面共用此脚本，保证与 /admin 单页后台头部和侧边栏一致。
(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const nav = $('#admin-nav');
  const shell = $('#admin-shell');
  const area = $('#operator-area');
  let csrf = '';

  function render(operator) {
    const loggedIn = Boolean(operator && operator.mfa_fresh);
    if (nav) nav.hidden = !loggedIn;
    if (shell) shell.classList.toggle('has-sidebar', loggedIn);
    if (!area) return;
    area.replaceChildren();
    if (!loggedIn) return;
    const name = document.createElement('span');
    name.className = 'muted';
    name.textContent = operator.username;
    const out = document.createElement('button');
    out.type = 'button';
    out.className = 'text-button';
    out.textContent = I18N.t('退出');
    out.addEventListener('click', async () => {
      out.disabled = true;
      try {
        await fetch('/api/admin/logout', {
          method: 'POST',
          credentials: 'same-origin',
          headers: {'X-CSRFToken': csrf},
        });
      } finally {
        location.href = '/admin';
      }
    });
    area.append(name, out);
  }

  $('#language-select')?.addEventListener('change', event => I18N.setLanguage(event.target.value));

  fetch('/api/session', {credentials: 'same-origin', cache: 'no-store'})
    .then(response => response.json())
    .then(session => {
      csrf = session.csrf || '';
      render(session.operator);
    })
    .catch(() => render(null));
})();
