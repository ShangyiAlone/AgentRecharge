'use strict';
(() => {
  const manager = document.getElementById('image-manager');
  if (!manager) return;
  const body = document.getElementById('id_body');
  const input = document.getElementById('image-input');
  const uploadButton = document.getElementById('image-upload');
  const grid = document.getElementById('image-grid');
  const staticGrid = document.getElementById('static-grid');
  const staticEmpty = document.getElementById('static-empty');
  const status = document.getElementById('image-status');
  const csrf = document.querySelector('#post-form [name="csrfmiddlewaretoken"]')?.value || '';
  const postId = manager.dataset.postId || '';
  const deleteTemplate = manager.dataset.deleteTemplate;
  const repoDeleteUrl = manager.dataset.deleteRepoUrl || '';
  const githubEnabled = manager.dataset.githubEnabled === '1';

  const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));

  function insertAtCursor(text) {
    const start = body.selectionStart ?? body.value.length;
    const end = body.selectionEnd ?? start;
    body.value = body.value.slice(0, start) + text + body.value.slice(end);
    const position = start + text.length;
    body.focus();
    body.setSelectionRange(position, position);
    body.dispatchEvent(new Event('input', {bubbles: true}));
  }

  function removeReference(url) {
    const escaped = url.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const pattern = new RegExp(`!\\[[^\\]]*\\]\\(${escaped}(?:\\s+"[^"]*")?\\)|\\[[^\\]]*\\]\\(${escaped}\\)`, 'g');
    body.value = body.value.replace(pattern, '').replace(/\n{3,}/g, '\n\n').trim();
    body.dispatchEvent(new Event('input', {bubbles: true}));
  }

  async function post(url, formData) {
    const response = await fetch(url, {
      method: 'POST', body: formData, cache: 'no-store',
      headers: {'X-CSRFToken': csrf},
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.error || '操作失败。');
    return result;
  }

  function addImageCard(id, url, filename, size) {
    const figure = document.createElement('figure');
    figure.className = 'blog-image-item';
    figure.dataset.id = id;
    figure.dataset.url = url;
    figure.innerHTML = `<img src="${escapeHtml(url)}" alt="${escapeHtml(filename)}" loading="lazy">
      <figcaption>${escapeHtml(filename)} · ${size} B</figcaption>
      <button class="button small danger" type="button" data-delete-image>删除图片</button>`;
    grid.append(figure);
  }

  async function deleteImage(figure) {
    const name = figure.querySelector('figcaption')?.textContent || '这张图片';
    if (!confirm(`删除 ${name}？会同时从正文中移除引用，且无法恢复。`)) return;
    const id = figure.dataset.id;
    const url = figure.dataset.url;
    try {
      await post(deleteTemplate.replace('00000000-0000-0000-0000-000000000000', id), new FormData());
      removeReference(url);
      figure.remove();
      status.textContent = '图片已删除。';
    } catch (error) {
      status.textContent = error.message;
    }
  }

  async function upload() {
    const files = [...input.files];
    if (!files.length) { status.textContent = '请先选择图片。'; return; }
    if (githubEnabled && !postId) { status.textContent = '请先保存草稿，再上传图片。'; return; }
    uploadButton.disabled = true;
    status.textContent = '正在上传…';
    try {
      for (const file of files) {
        const formData = new FormData();
        formData.append('image', file);
        if (postId) formData.append('post_id', postId);
        const result = await post(manager.dataset.uploadUrl, formData);
        insertAtCursor(`\n\n![${result.filename}](${result.url})\n`);
        if (result.id) addImageCard(result.id, result.url, result.filename, result.size);
        renderStaticImages();
      }
      input.value = '';
      status.textContent = '已插入正文，记得保存文章。';
    } catch (error) {
      status.textContent = error.message;
    } finally {
      uploadButton.disabled = false;
    }
  }

  function renderStaticImages() {
    const found = new Set();
    const pattern = /!\[[^\]]*\]\((\/static\/blog\/[^)\s]+)[^)]*\)|!\[[^\]]*\]\((\/blog\/asset\/blog\/[^)\s]+)[^)]*\)/g;
    let match;
    while ((match = pattern.exec(body.value))) found.add(match[1] || match[2]);
    staticGrid.replaceChildren();
    for (const url of found) {
      const isRepoImage = githubEnabled && postId &&
        (url.startsWith('/static/blog/') || url.startsWith('/blog/asset/blog/'));
      const figure = document.createElement('figure');
      figure.className = 'blog-image-item';
      figure.innerHTML = `<img src="${escapeHtml(url)}" alt="" loading="lazy">
        <figcaption>${escapeHtml(url.split('/').pop())}</figcaption>
        <button class="button small ${isRepoImage ? 'danger' : 'secondary'}" type="button">${isRepoImage ? '删除仓库图片' : '从正文移除'}</button>`;
      figure.querySelector('button').addEventListener('click', async () => {
        if (!confirm(isRepoImage ? '删除仓库中的图片文件，并从正文移除引用？' : '从正文移除这张图片的引用？')) return;
        if (postId) {
          try {
            const data = new FormData();
            data.append('post_id', postId);
            data.append('url', url);
            if (isRepoImage) {
              const result = await post(repoDeleteUrl, data);
              body.value = result.body ?? removeReferenceValue(url);
            } else {
              await post(manager.dataset.unlinkUrl, data);
              removeReference(url);
            }
          } catch (error) { status.textContent = error.message; return; }
        } else {
          removeReference(url);
        }
        renderStaticImages();
        status.textContent = isRepoImage ? '仓库图片已删除。' : '已从正文移除，记得保存文章。';
      });
      staticGrid.append(figure);
    }
    staticEmpty.hidden = found.size > 0;
    staticGrid.hidden = found.size === 0;
  }

  function removeReferenceValue(url) {
    const escaped = url.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const pattern = new RegExp(`!\\[[^\\]]*\\]\\(${escaped}(?:\\s+"[^"]*")?\\)|\\[[^\\]]*\\]\\(${escaped}\\)`, 'g');
    return body.value.replace(pattern, '').replace(/\n{3,}/g, '\n\n').trim();
  }

  uploadButton.addEventListener('click', upload);
  input.addEventListener('change', () => { status.textContent = ''; });
  grid.addEventListener('click', event => {
    const button = event.target.closest('[data-delete-image]');
    if (button) deleteImage(button.closest('figure'));
  });
  body.addEventListener('input', renderStaticImages);
  renderStaticImages();
})();
