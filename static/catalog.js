'use strict';
I18N.setLanguage(I18N.language);
document.getElementById('language-select')?.addEventListener('change', event => {
  I18N.setLanguage(event.target.value);
  document.dispatchEvent(new Event('catalog-language-change'));
});

const contactDialog = document.getElementById('store-contacts');
const contactStatus = document.getElementById('store-contact-status');
function renderContacts(list) {
  if (!list) return;
  list.replaceChildren();
  for (const contact of window.CustomerContacts) {
    const card = document.createElement('div');
    card.className = 'contact-card';
    const link = document.createElement('a');
    link.href = contact.url;
    if (contact.url.startsWith('https:')) {
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
    }
    const label = document.createElement('span');
    label.textContent = I18N.t(contact.label) + ' ↗';
    const value = document.createElement('strong');
    const identifier = document.createElement('bdi');
    identifier.dir = 'ltr';
    identifier.textContent = contact.value;
    value.append(identifier);
    link.append(label, value);
    const copy = document.createElement('button');
    copy.className = 'button small secondary';
    copy.type = 'button';
    copy.dataset.copyContact = contact.id;
    copy.textContent = I18N.t('复制');
    card.append(link, copy);
    list.append(card);
  }
}

const productContacts = document.getElementById('product-contacts');
renderContacts(productContacts);
document.addEventListener('catalog-language-change', () => renderContacts(productContacts));
document.addEventListener('click', async event => {
  if (event.target.closest('[data-contact-open]')) {
    renderContacts(document.getElementById('store-contact-list'));
    contactStatus.textContent = '';
    contactDialog.showModal();
    I18N.lock(true);
  }
  if (event.target.closest('[data-contact-close]')) contactDialog.close();
  const copyButton = event.target.closest('[data-copy-contact]');
  if (copyButton) {
    const contact = window.CustomerContacts.find(item => item.id === copyButton.dataset.copyContact);
    const status = copyButton.closest('#product-contacts') ? document.getElementById('product-contact-status') : contactStatus;
    try {
      await navigator.clipboard.writeText(contact.value);
      status.textContent = I18N.t('联系方式已复制。');
    } catch {
      status.textContent = I18N.t('复制失败，请手动选中联系方式复制。');
    }
  }
});
contactDialog.addEventListener('close', () => I18N.lock(false));
