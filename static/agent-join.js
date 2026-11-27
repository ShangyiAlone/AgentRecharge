'use strict';
(() => {
  const panel = document.getElementById('join-panel');
  const form = document.getElementById('join-form');
  if (!panel || !form) return;
  const error = document.getElementById('join-error');
  const button = form.querySelector('button[type="submit"]');
  const csrf = form.querySelector('[name="csrfmiddlewaretoken"]')?.value || '';

  form.addEventListener('submit', async event => {
    event.preventDefault();
    error.hidden = true;
    button.disabled = true;
    const raw = Object.fromEntries(new FormData(form));
    try {
      const response = await fetch('/api/agent/join', {
        method: 'POST',
        cache: 'no-store',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
        body: JSON.stringify({
          token: panel.dataset.token,
          username: raw.username,
          password: raw.password,
          name: raw.name,
          contact: raw.contact,
        }),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.error || '开通失败。');
      location.href = '/agent';
    } catch (exception) {
      error.textContent = exception.message;
      error.hidden = false;
    } finally {
      button.disabled = false;
    }
  });
})();
