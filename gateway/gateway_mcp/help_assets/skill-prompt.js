(() => {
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
