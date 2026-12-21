(() => {
    const zip = document.getElementById('ak-zip');
    const report = document.getElementById('ak-zip-state');
    if (zip && report) zip.addEventListener('click', async event => {
        event.preventDefault();
        if (zip.hasAttribute('aria-busy')) return;
        zip.setAttribute('aria-busy', 'true');
        report.textContent = 'Проверяем файлы…';
        try {
            const response = await fetch(zip.href, {credentials: 'same-origin', mode: 'same-origin',
                cache: 'no-store', redirect: 'error'});
            if (!response.ok || response.headers.get('Content-Type') !== 'application/zip') {
                report.textContent = response.status === 403
                    ? 'Откройте карточку заново и проверьте доступ.'
                    : 'Не удалось подготовить ZIP. Обратитесь к владельцу навыка.';
                return;
            }
            const bytes = await response.arrayBuffer();
            const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
            const hex = Array.from(digest, n => n.toString(16).padStart(2, '0')).join('');
            if (hex !== response.headers.get('X-Package-SHA256')) throw new Error('archive changed');
            const save = document.createElement('a');
            save.href = URL.createObjectURL(new Blob([bytes], {type:'application/zip'}));
            save.download = zip.download;
            save.textContent = 'Сохранить проверенный архив';
            report.replaceChildren(save);
            save.click();
            setTimeout(() => {
                URL.revokeObjectURL(save.href);
                if (save.isConnected) report.textContent = 'Чтобы скачать ещё раз, нажмите «Скачать ZIP».';
            }, 60000);
        } catch {
            report.textContent = 'Не удалось проверить архив. Обновите карточку и попробуйте ещё раз.';
        } finally {
            zip.removeAttribute('aria-busy');
        }
    });
    window.akCopyPrompt = async (prompt, button, status) => {
        function selectPrompt() {
            prompt.focus({preventScroll: true});
            prompt.select();
            return document.activeElement === prompt &&
                prompt.selectionStart === 0 && prompt.selectionEnd === prompt.value.length;
        }

        function copySelection() {
            try {
                return selectPrompt() && document.execCommand('copy') === true;
            } catch {
                return false;
            }
        }

        status.textContent = '';
        if (!prompt.value.trim()) {
            status.textContent = 'Запрос пуст. Откройте карточку навыка заново.';
            return;
        }
        // Bitrix24 embeds this page without clipboard-write. Copy the selected
        // text during the click, before an await can consume user activation.
        const embedded = window.self !== window.top;
        let copied = embedded && copySelection();
        if (!copied) {
            try {
                await navigator.clipboard.writeText(prompt.value);
                copied = true;
            } catch {
                if (!embedded) copied = copySelection();
            }
        }
        if (copied) {
            if (document.activeElement === prompt) button.focus({preventScroll: true});
            status.textContent = 'Запрос скопирован. Вставьте его в чат Коворк/Код.';
        } else {
            status.textContent = selectPrompt()
                ? 'Текст выделен. Нажмите Ctrl+C (на Mac — ⌘C) или выберите «Копировать».'
                : 'Выделите запрос и выберите «Копировать».';
        }
        return copied;
    };

    const button = document.getElementById('copy-task');
    const prompt = document.getElementById('task-prompt');
    const status = document.getElementById('copy-status');
    if (!button || !prompt || !status) return;
    let copying = false;
    button.hidden = false;
    button.addEventListener('click', async () => {
        if (copying) return;
        copying = true;
        const preview = document.getElementById('connection-preview');
        const reveal = preview && !preview.open;
        try {
            // Framed copy requires a visible selection during the click.
            if (reveal) preview.open = true;
            const copied = await window.akCopyPrompt(prompt, button, status);
            if (copied && reveal) preview.open = false;
        } finally {
            copying = false;
        }
    });
})();
