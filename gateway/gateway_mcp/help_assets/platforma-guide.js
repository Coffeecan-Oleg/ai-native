/* Keep the static guide readable without JavaScript or clipboard access. */
(() => {
  'use strict';
  const root = document.querySelector('.cg');
  if (!root) return;
  const links = Array.from(root.querySelectorAll('nav a'));
  const panels = Array.from(root.querySelectorAll('article'));
  const select = root.querySelector('select');
  function show(id) {
    if (!panels.some(panel => panel.id === id)) id = panels[0].id;
    for (const panel of panels) panel.hidden = panel.id !== id;
    for (const link of links) {
      if (link.hash === '#' + id) link.setAttribute('aria-current', 'true');
      else link.removeAttribute('aria-current');
    }
    select.value = id;
  }
  for (const link of links) link.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    show(link.hash.slice(1));
  });
  select.addEventListener('change', () => show(select.value));
  window.addEventListener('hashchange', () => {
    if (location.hash.startsWith('#connect-')) show(location.hash.slice(1));
  });
  show(location.hash.slice(1));
  select.parentElement.hidden = false;
  root.classList.add('cg-ready');
  if (typeof window.akCopyPrompt !== 'function') return;
  for (const field of root.querySelectorAll('.cg-copy')) {
    const text = field.querySelector('textarea');
    const button = field.querySelector('button');
    const status = field.querySelector('small');
    button.hidden = false;
    button.setAttribute('aria-label', 'Копировать · ' + field.querySelector('span').textContent);
    button.addEventListener('click', async () => {
      if (await window.akCopyPrompt(text, button, status)) status.textContent = 'Скопировано';
    });
  }
})();

/* Local-only intake: no HTTP submission, browser storage or external scripts. */
(() => {
  'use strict';
  const fields = Array.from(document.querySelectorAll('[data-card-answer]'));
  const output = document.getElementById('card-output');
  const copy = document.getElementById('card-copy');
  const download = document.getElementById('card-download');
  const status = document.getElementById('card-status');
  if (!output || !copy || !download || !status || fields.length !== 10) return;

  function update() {
    const answers = fields.map(field => {
      const question = field.closest('label').querySelector('span').textContent;
      return question + '\nОтвет: ' + (field.value.trim() || 'не указано');
    });
    output.value = output.dataset.intro + '\n\n' + answers.join('\n\n') + '\n\n' + output.dataset.footer;
    status.textContent = 'Изменения только в этом окне. Сохраните карточку перед обновлением или закрытием страницы.';
  }
  fields.forEach(field => field.addEventListener('input', update));
  copy.disabled = false;
  download.disabled = false;
  copy.addEventListener('click', async () => {
    try {
      if (!navigator.clipboard || !navigator.clipboard.writeText) throw new Error('clipboard unavailable');
      await navigator.clipboard.writeText(output.value);
      status.textContent = 'Карточка скопирована. Передайте её Олегу привычным рабочим способом.';
    } catch (_) {
      output.focus();
      output.select();
      status.textContent = 'Текст выделен. Нажмите Ctrl+C или выберите «Копировать» в меню устройства.';
    }
  });
  download.addEventListener('click', () => {
    const blob = new Blob(['\uFEFF', output.value], {type: 'text/plain;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'Карточка-подключения-сервиса.txt';
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    status.textContent = 'Скачивание карточки запрошено. Проверьте папку загрузок и передайте файл Олегу.';
  });
})();
