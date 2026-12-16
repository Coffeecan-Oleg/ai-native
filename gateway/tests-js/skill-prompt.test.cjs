// Run the shipped skill-card script with controlled clipboard responses.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../gateway_mcp/help_assets/skill-prompt.js'), 'utf8');

function fixture({embedded = true, command = () => true, write = async () => {}} = {}) {
    const calls = [];
    const document = {
        execCommand(action) {
            calls.push([action, document.activeElement === prompt,
                prompt.value.slice(prompt.selectionStart, prompt.selectionEnd)]);
            return command();
        },
        getElementById(id) {
            return {'copy-task': button, 'task-prompt': prompt, 'copy-status': status}[id];
        }
    };
    const button = {
        hidden: true,
        addEventListener(event, handler) { this[event] = handler; },
        focus() { document.activeElement = this; }
    };
    const prompt = {
        value: 'Сделай протокол.\n«Решения» & ответственные <проект> 🚀',
        focus() { document.activeElement = this; },
        select() { this.selectionStart = 0; this.selectionEnd = this.value.length; }
    };
    const status = {textContent: ''};
    const navigator = {clipboard: {writeText(value) {
        calls.push(['write', value]);
        return write(value);
    }}};
    const self = {};
    vm.runInNewContext(source, {document, navigator, window: {self, top: embedded ? {} : self}});
    assert.equal(button.hidden, false);
    assert.deepEqual(calls, []);
    return {button, prompt, status, calls, document, navigator};
}

test('embedded: copy the entire prompt synchronously during the click without an async permission request', async () => {
    const f = fixture();
    const first = f.button.click();
    assert.deepEqual(f.calls, [['copy', true, f.prompt.value]]);
    await first;
    assert.equal(f.document.activeElement, f.button);
    assert.match(f.status.textContent, /Запрос скопирован.*Коворк\/Код/);
    f.prompt.value = 'Другой запрос';
    await f.button.click();
    assert.deepEqual(f.calls[1], ['copy', true, f.prompt.value]);
});

test('standalone: prefer the native clipboard API and ignore duplicate clicks while pending', async () => {
    let finish;
    const f = fixture({embedded: false, write: () => new Promise(resolve => { finish = resolve; })});
    const first = f.button.click();
    await f.button.click();
    assert.equal(f.status.textContent, '');
    assert.deepEqual(f.calls, [['write', f.prompt.value]]);
    finish();
    await first;
    assert.match(f.status.textContent, /Запрос скопирован/);
});

test('standalone: denied write falls back to copying only the selected prompt', async () => {
    const f = fixture({embedded: false, write: async () => { throw Error('denied'); }});
    await f.button.click();
    assert.deepEqual(f.calls, [['write', f.prompt.value], ['copy', true, f.prompt.value]]);
    assert.match(f.status.textContent, /Запрос скопирован/);
});

test('embedded: unavailable selection command can fall back to an allowed native write', async () => {
    const f = fixture();
    delete f.document.execCommand;
    await f.button.click();
    assert.deepEqual(f.calls, [['write', f.prompt.value]]);
    assert.match(f.status.textContent, /Запрос скопирован/);
});

test('denied methods leave a full selection and replace stale success with manual instructions', async () => {
    let allowed = true;
    const f = fixture({command: () => allowed, write: async () => { throw Error('blocked'); }});
    await f.button.click();
    allowed = false;
    await f.button.click();
    assert.equal(f.document.activeElement, f.prompt);
    assert.equal(f.prompt.selectionStart, 0);
    assert.equal(f.prompt.selectionEnd, f.prompt.value.length);
    assert.match(f.status.textContent, /Текст выделен.*Ctrl\+C/);
    assert.doesNotMatch(f.status.textContent, /скопирован/);
});

test('unfocused field cannot cause copying an unrelated selection', async () => {
    const f = fixture();
    f.prompt.focus = () => {};
    delete f.navigator.clipboard;
    await f.button.click();
    assert.deepEqual(f.calls, []);
    assert.match(f.status.textContent, /Выделите запрос/);
});

test('empty prompt leaves the clipboard unchanged', async () => {
    const f = fixture();
    f.prompt.value = '   ';
    await f.button.click();
    assert.deepEqual(f.calls, []);
    assert.match(f.status.textContent, /Запрос пуст/);
});
