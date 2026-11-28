'use strict';
(() => {
  const {t, html} = I18N;
  const rows = document.getElementById('product-rows');
  const dialog = document.getElementById('product-dialog');
  const editor = document.getElementById('product-editor');
  const error = document.getElementById('catalog-error');
  const editorError = document.getElementById('product-editor-error');
  const status = document.getElementById('catalog-status');
  let products = [];
  let editing = null;
  let csrf = '';
  let saving = false;

  const escape = value => String(value ?? '').replace(/[&<>"']/g, character => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[character]
  ));
  const money = cents => new Intl.NumberFormat(I18N.locale, {style: 'currency', currency: 'CNY'}).format(cents / 100);
  const physical = () => ['eSIM 空白卡', 'eSIM 读卡器'].includes(editor.elements.platform.value);
  function syncType() {
    document.getElementById('cny-price-field').hidden = physical();
    document.getElementById('stock-field').hidden = !physical();
    editor.elements.stock.required = physical();
  }
  editor.elements.platform.addEventListener('change', syncType);

  function requireLogin() {
    document.getElementById('catalog-login').hidden = false;
    document.getElementById('catalog-table').hidden = true;
    document.getElementById('add-product').hidden = true;
  }

  async function api(path, body) {
    const response = await fetch(path, {
      method: body === undefined ? 'GET' : 'POST',
      credentials: 'same-origin',
      cache: 'no-store',
      headers: body === undefined ? {} : {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(20000),
    });
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 401 || response.status === 403) requireLogin();
      throw new Error(t(result.error || '请求失败。'));
    }
    return result;
  }

  function render() {
    rows.innerHTML = products.map(product => html`
      <tr>
        <td><strong>${escape(product.name)}</strong><small>${escape(product.platform)}</small><small>${escape(product.description)}</small></td>
        <td>${product.is_physical ? (product.usdt_cents == null ? t('待设置') : (product.usdt_cents / 100).toFixed(2) + ' USDT') : (product.sale_cents === null ? t('待设置') : money(product.sale_cents))}${product.is_physical ? '<small>库存 ' + product.stock + ' 件</small>' : ''}</td>
        <td><span class="product-status ${product.active ? 'active' : ''}">${product.active ? t('已上架') : t('未上架')}</span></td>
        <td><div class="admin-row-actions">
          <button class="button small secondary" type="button" data-edit-product="${product.id}">${t('编辑商品')}</button>
          <button class="button small danger" type="button" data-delete-product="${product.id}">${t('删除商品')}</button>
        </div></td>
      </tr>`).join('');
    if (!products.length) rows.innerHTML = html`<tr><td colspan="4">暂无商品，请新增方案。</td></tr>`;
  }

  function edit(product = null) {
    editing = product;
    editor.reset();
    editor.elements.name.value = product?.name || '';
    editor.elements.platform.value = product?.platform || 'GPT';
    editor.elements.description.value = product?.description || '';
    editor.elements.details.value = product?.details || '';
    editor.elements.price.value = product?.sale_cents == null ? '' : (product.sale_cents / 100).toFixed(2);
    editor.elements.usdt_price.value = product?.usdt_cents == null ? '' : (product.usdt_cents / 100).toFixed(2);
    editor.elements.stock.value = product?.stock ?? '';
    syncType();
    editor.elements.active.value = String(product?.active || false);
    const title = document.getElementById('product-editor-title');
    title.dataset.i18n = product ? '编辑商品' : '新增商品';
    title.textContent = t(title.dataset.i18n);
    editorError.textContent = '';
    dialog.showModal();
    editor.elements.name.focus();
  }

  function close() {
    if (!saving) dialog.close();
  }

  async function remove(product, button) {
    if (!confirm(`删除商品「${product.name}」？删除后无法恢复。已有订单的商品不能删除，可改为未上架。`)) return;
    button.disabled = true;
    status.textContent = '';
    try {
      await api('/api/ops/products', {action: 'delete', id: product.id});
      products = products.filter(item => item.id !== product.id);
      render();
      status.textContent = t('商品已删除。');
    } catch (failure) {
      status.textContent = failure.message;
    } finally {
      button.disabled = false;
    }
  }

  document.getElementById('add-product').addEventListener('click', () => edit());
  document.getElementById('close-editor').addEventListener('click', close);
  document.getElementById('cancel-editor').addEventListener('click', close);
  dialog.addEventListener('cancel', event => { if (saving) event.preventDefault(); });
  rows.addEventListener('click', event => {
    const editButton = event.target.closest('[data-edit-product]');
    if (editButton) {
      edit(products.find(product => product.id === editButton.dataset.editProduct));
      return;
    }
    const deleteButton = event.target.closest('[data-delete-product]');
    if (!deleteButton) return;
    const product = products.find(item => item.id === deleteButton.dataset.deleteProduct);
    if (product) remove(product, deleteButton);
  });
  editor.addEventListener('submit', async event => {
    event.preventDefault();
    if (saving) return;
    editorError.textContent = '';
    const price = physical() ? '' : I18N.digits(editor.elements.price.value);
    const active = editor.elements.active.value === 'true';
    if ((!price && active && !physical()) || (price && !/^(0|[1-9]\d{0,6})(\.\d{1,2})?$/.test(price))) {
      editorError.textContent = t('请填写大于零、最多两位小数的售价。');
      return;
    }
    const [yuan, fraction = ''] = price.split('.');
    const saleCents = price ? Number(yuan) * 100 + Number(fraction.padEnd(2, '0')) : null;
    if (saleCents !== null && saleCents <= 0) {
      editorError.textContent = t('请填写大于零、最多两位小数的售价。');
      return;
    }
    const usdtPrice = I18N.digits(editor.elements.usdt_price.value);
    if (usdtPrice && (!/^(0|[1-9]\d{0,6})(\.\d{1,2})?$/.test(usdtPrice) || Number(usdtPrice) <= 0)) {
      editorError.textContent = t('请填写大于零、最多两位小数的售价。');
      return;
    }
    const [usdtWhole, usdtFraction = ''] = usdtPrice.split('.');
    const usdtCents = usdtPrice ? Number(usdtWhole) * 100 + Number(usdtFraction.padEnd(2, '0')) : null;
    const stock = I18N.digits(editor.elements.stock.value);
    if (physical() && (!/^\d{1,7}$/.test(stock) || Number(stock) > 1000000 || active && !usdtCents)) {
      editorError.textContent = '请设置有效库存；上架前需设置 USDT 售价。';
      return;
    }
    saving = true;
    I18N.lock(true);
    document.getElementById('save-product').disabled = true;
    try {
      const result = await api('/api/ops/products', {
        id: editing?.id,
        platform: editor.elements.platform.value,
        name: editor.elements.name.value,
        description: editor.elements.description.value,
        details: editor.elements.details.value,
        sale_cents: saleCents,
        usdt_cents: usdtCents,
        stock: physical() ? Number(stock) : null,
        active,
        target_label: editing?.target_label || '充值账户 ID / 邮箱',
        target_help: editing?.target_help || '仅用于核对账户。请勿填写密码、Cookie 或 Token。',
      });
      products = [result.product, ...products.filter(product => product.id !== result.product.id)];
      render();
      dialog.close();
      status.textContent = t('商品已保存。');
    } catch (failure) {
      editorError.textContent = failure.name === 'TimeoutError' || failure instanceof TypeError
        ? t('连接中断，请刷新页面检查保存结果。') : failure.message;
    } finally {
      saving = false;
      I18N.lock(false);
      document.getElementById('save-product').disabled = false;
    }
  });
  document.addEventListener('catalog-language-change', () => { render(); status.textContent = ''; });

  async function initialize() {
    const session = await api('/api/session');
    csrf = session.csrf;
    if (!session.operator?.mfa_fresh) { requireLogin(); return; }
    products = (await api('/api/ops/products')).items;
    render();
    document.getElementById('catalog-table').hidden = false;
    document.getElementById('add-product').hidden = false;
  }
  initialize().catch(failure => { error.textContent = failure.message; });
})();
