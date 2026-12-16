(() => {
    'use strict';
    const root = document.querySelector('[data-ak-workspace]');
    if (!root || !window.HTMLDialogElement) return;
    const endpoint = '/platforma/skills/personal';
    const symbols = root.querySelector('template').content;
    const el = (tag, cls, text) => {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text) node.textContent = text;
        return node;
    };
    const icon = key => symbols.querySelector('[data-symbol="' + key + '"] svg').cloneNode(true);
    function button(cls, label, handler, glyph) {
        const node = el('button', cls, label);
        node.type = 'button';
        if (glyph) node.prepend(icon(glyph));
        node.addEventListener('click', handler);
        return node;
    }
    const message = el('div', 'ak-toast');
    message.setAttribute('role', 'status');
    document.body.append(message);
    let dismiss;
    function notice(text) {
        clearTimeout(dismiss);
        message.textContent = text;
        dismiss = setTimeout(() => { message.textContent = ''; }, 4300);
    }

    let state, items, favorites;
    async function request(action, ids) {
        const headers = {'X-Platforma-Workspace': '1'};
        const options = {headers, credentials: 'same-origin', mode: 'same-origin', cache: 'no-store',
                         redirect: 'error', referrerPolicy: 'no-referrer'};
        if (action) {
            headers['Content-Type'] = 'application/json';
            Object.assign(options, {method: 'POST', keepalive: true, body: JSON.stringify({action, ids, csrf: state.csrf})});
        }
        const res = await fetch(endpoint, options);
        if (!res.ok) throw Error('workspace');
        return res.json();
    }
    function updateBadge() {
        document.querySelectorAll('.nav-link[href="/platforma/skills?section=favorites"]').forEach(link => {
            link.querySelector('.ak-badge')?.remove();
            if (favorites.size) link.append(el('span', 'ak-badge', String(favorites.size)));
        });
    }
    function remember(item) {
        request('recent', [item.id]).then(() => {
            const recent = document.querySelector('[data-section="recent"]');
            if (!recent || recent.querySelector('[name="q"]').value) return;
            const link = [...recent.querySelectorAll('.ak-result')].find(a => a.dataset.skill === item.id);
            if (link) recent.querySelector('.ak-results').prepend(link.closest('.ak-tile'));
        }).catch(() => notice('Не удалось обновить недавние навыки. Обновите страницу.'));
    }
    function star(item) {
        const toggle = button('ak-star', '', async () => {
            const on = !favorites.has(item.id);
            toggle.disabled = true;
            try {
                await request(on ? 'favorite' : 'unfavorite', [item.id]);
                if (on) favorites.add(item.id);
                else favorites.delete(item.id);
                display();
                updateBadge();
                if (!on && document.querySelector('[data-section="favorites"]')) {
                    location.reload();
                    return;
                }
                notice(on ? 'Навык добавлен в избранное' : 'Навык убран из избранного');
            } catch {
                notice('Не удалось сохранить избранное. Обновите страницу и повторите.');
            } finally { toggle.disabled = false; }
        }, 'favorites');
        function display() {
            const on = favorites.has(item.id);
            toggle.title = (on ? 'Убрать из избранного' : 'Добавить в избранное') + ' · ' + item.title;
            toggle.setAttribute('aria-label', toggle.title);
            toggle.setAttribute('aria-pressed', String(on));
        }
        display();
        return toggle;
    }
    function tag(item) {
        const line = el('span', 'ak-tag', item.topic);
        const glyph = el('span', 'ak-glyph ak-' + item.slug);
        glyph.append(icon(item.slug));
        line.prepend(glyph);
        return line;
    }
    function dialog(title, cls) {
        const box = el('dialog', 'ak-modal ' + cls);
        const head = el('div', 'ak-line');
        const heading = el('h2', '', title);
        heading.id = 'ak-modal-title';
        box.setAttribute('aria-labelledby', heading.id);
        const close = button('ak-close', '×', () => box.close());
        close.setAttribute('aria-label', 'Закрыть');
        head.append(heading, close);
        box.append(head);
        box.addEventListener('click', event => {
            if (event.target !== box) return;
            const r = box.getBoundingClientRect();
            if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) box.close();
        });
        box.addEventListener('close', () => box.remove(), {once:true});
        document.body.append(box);
        return box;
    }
    function field(item) {
        const text = el('textarea');
        text.readOnly = true;
        text.value = item.prompt;
        text.setAttribute('aria-label', 'Запрос для Коворк/Код');
        return text;
    }
    function preview(item, href, manual = false) {
        const box = dialog(item.action || item.title, 'ak-drawer');
        box.prepend(tag(item));
        const text = field(item);
        const status = el('div', 'ak-feedback');
        status.setAttribute('role', 'status');
        const copy = button('ak-primary', 'Скопировать запрос', async () => {
            await window.akCopyPrompt(text, copy, status);
        }, 'copy');
        const full = el('a', 'ak-full', 'Открыть полную карточку');
        full.href = href;
        full.append(icon('next'));
        box.append(el('p', '', 'Вставьте запрос в Коворк/Код и добавьте разрешённые материалы.'),
            text, copy, status, el('h3', '', 'Что подготовить'), el('p', '', item.materials),
            el('h3', '', 'Как проверить ответ'), el('p', '', item.check), full);
        box.showModal();
        if (manual) {
            text.focus();
            text.select();
            status.textContent = 'Скопируйте выделенный текст вручную с помощью Ctrl+C или ⌘C.';
        }
        remember(item);
    }
    function enhance(card, link, item) {
        card.append(star(item));
        if (!item.prompt) return;
        link.addEventListener('click', event => {
            if (event.ctrlKey || event.shiftKey || event.metaKey || event.altKey || event.button) return;
            event.preventDefault();
            preview(item, link.href);
        });
        const copy = button('ak-fast', 'Скопировать запрос', async () => {
            if (copy.disabled) return;
            copy.disabled = true;
            const text = field(item);
            text.className = 'ak-transfer';
            document.body.append(text);
            const status = el('span');
            try {
                if (await window.akCopyPrompt(text, copy, status)) {
                    remember(item);
                    notice(status.textContent);
                } else {
                    preview(item, link.href, true);
                }
            } finally {
                text.remove();
                copy.disabled = false;
                if (!document.querySelector('.ak-modal[open]')) copy.focus({preventScroll:true});
            }
        }, 'copy');
        card.append(copy);
    }
    function presets() {
        const grid = document.querySelector('.ak-examples');
        const cards = [];
        for (const id of state.quick) {
            const item = items.get(id);
            if (!item || !item.action) continue;
            const card = el('article','ak-tile');
            const link = el('a','ak-open');
            link.href = '/platforma/skills/view?id=' + encodeURIComponent(id);
            link.append(tag(item), el('strong','',item.action), el('span','ak-blurb',item.outcome), icon('next'));
            card.append(link);
            enhance(card, link, item);
            cards.push(card);
        }
        if (cards.length) grid.replaceChildren(...cards);
    }
    function setup() {
        const box = dialog('Быстрый старт', 'ak-picker');
        const selected = new Set(state.quick);
        const count = el('div', 'ak-count');
        count.setAttribute('role','status');
        const choices = el('div', 'ak-choices');
        const buttons = el('div', 'ak-line');
        const reset = button('ak-minor', 'Вернуть стандартные', () => save('reset'));
        const apply = button('ak-primary', 'Сохранить', () => save('quick'));
        buttons.append(reset, apply);
        box.append(el('p', '', 'Выберите три задачи для главной страницы. Чтобы заменить задачу, сначала снимите отметку.'),
                   count, choices, buttons);
        function update() {
            count.textContent = 'Выбрано ' + selected.size + ' из 3';
            apply.disabled = selected.size !== 3;
            choices.querySelectorAll('input').forEach(input => {
                input.disabled = selected.size === 3 && !input.checked;
            });
        }
        async function save(action) {
            reset.disabled = apply.disabled = true;
            choices.inert = true;
            try {
                const added = [...selected].filter(k => !state.quick.includes(k));
                const ids = state.quick.map(k => selected.has(k) ? k : added.shift());
                await request(action, action === 'quick' ? ids : []);
                if (action === 'reset') { location.reload(); return; }
                state.quick = ids;
                presets();
                box.close();
                notice('Быстрый старт сохранён');
            } catch {
                choices.inert = false;
                update();
                reset.disabled = false;
                count.textContent = 'Не удалось сохранить. Обновите страницу и повторите.';
            }
        }
        const options = [...items.values()].filter(item => item.action);
        options.sort((a, b) => a.action.localeCompare(b.action, 'ru'));
        for (const item of options) {
            const label = el('label');
            const check = el('input');
            check.type = 'checkbox';
            check.checked = selected.has(item.id);
            check.addEventListener('change', () => {
                if (check.checked) selected.add(item.id);
                else selected.delete(item.id);
                update();
            });
            const glyph = el('span', 'ak-glyph ak-' + item.slug);
            glyph.append(icon(item.slug));
            label.append(check, glyph, el('span', '', item.action));
            choices.append(label);
        }
        update();
        box.showModal();
    }
    async function init() {
        try {
            state = await request();
            items = new Map(state.items.map(item => [item.id, item]));
            favorites = new Set(state.favorites);
            updateBadge();
            if (root.dataset.akWorkspace === 'home') {
                presets();
                const tune = document.getElementById('ak-setup');
                if (state.quick.length === 3) {
                    tune.hidden = false;
                    tune.addEventListener('click', setup);
                }
                document.querySelectorAll('.ak-topic[data-topic]').forEach(node => {
                    const total = state.items.filter(item => item.slug === node.dataset.topic).length;
                    node.append(el('span','ak-number',String(total)), icon('next'));
                });
                if (frame) window.BX24?.fitWindow?.();
            } else if (root.dataset.akWorkspace === 'detail') {
                const item = items.get(root.dataset.skill);
                if (item) {
                    const favorite = star(item);
                    favorite.append('Избранное');
                    root.append(favorite);
                    remember(item);
                }
            } else {
                for (const link of document.querySelectorAll('.ak-result[data-skill]')) {
                    const item = items.get(link.dataset.skill);
                    if (!item) continue;
                    const card = el('article','ak-tile');
                    link.replaceWith(card);
                    card.append(link);
                    enhance(card, link, item);
                }
            }
        } catch {
            root.append(el('p', 'ak-feedback', 'Личные настройки не загрузились. Обновите страницу или откройте каталог.'));
        }
    }
    const frame = document.getElementById('bitrix-frame-status');
    if (!frame || frame.dataset.state === 'ready') init();
    else {
        const observer = new MutationObserver(() => {
            if (frame.dataset.state !== 'ready') return;
            observer.disconnect();
            init();
        });
        observer.observe(frame, {attributes:true, attributeFilter:['data-state']});
    }
})();
