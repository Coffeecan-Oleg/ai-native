// User text stays in this closure. Only finite help concepts can cross the model boundary.
(() => {
  'use strict';
  const signals = [
    ['timeout', 'ист[её]к|просроч.{0,12}метк|метк.{0,14}просроч|устарел.{0,12}метк'],
    ['denied', 'прав[ао]? доступ|нет прав|нет доступа|отка[зж]|не пуска|запрещ|закрыт|ограничен доступ|не хватает прав|доступа нет'],
    ['download', 'скач.{0,18}(файл|отчет|результат)|файл провер|результат проверк|отчет.{0,14}(подключ|диагност|провер)'],
    ['diagnostic', 'провер.{0,18}(подключ|связ|mcp|мсп|мср|коннектор)|не (дош|видит инструмент|приш|получен|получил|подключ)|метк|диагност|нет инструмент|(не работает|не ви(жу|дит)|нет|недоступен).{0,16}(mcp|мср|подключ|коннектор|общие навыки)|коннектор.{0,18}не (вид|работ)|gateway_access_profile'],
    ['clipboard', 'копир|буфер|ctrl\\+c|выдел.{0,10}текст'],
    ['shortcuts', 'быстр.{0,5}старт|главн.{0,10}(карточ|задач|страниц)|настро.{0,15}(карточ|главн)|три карточ|замен.{0,15}задач'],
    ['saved', 'избранн|звезд|закладк|сохран.{0,10}навык|закреп'],
    ['history', 'недавн|вчера|недавно откры|истори|последн.{0,10}навык|открывал|прошл.{0,6}раз'],
    ['review', 'публикац|опубликов|опублик|согласован|на проверк|поделит|расшар|коллег.{0,18}(не вид|пуст|доступ|видел)|не видят|черновик'],
    ['edition', 'нов.{0,5}верси|измен.{0,15}навык|обнов.{0,12}навык|управ.{0,10}верси'],
    ['file', 'загруз|добав.{0,10}навык|выгруз.{0,12}навык|\\.md|zip|созда.{0,10}навык'],
    ['login', 'подключ|войти|вход|авторизац|oauth|адрес|портал|ссылк.{0,10}mcp'],
    ['definition', 'что такое|чем отлич|в чем разниц|для чего нужен'],
    ['first', 'с чего начать|начать работ|впервые|первый раз|знаком|нович|освоит'],
    ['notes', 'протокол|совещани|итог.{0,14}(встреч|созвон)|договоренност|поручени'],
    ['chat', 'встав|как примен|как использова|как запуст|куда отправ|открыть чат|нет файлов|не хватает файлов|пакет навыка|скачать (навык|zip)|где взять шаблон'],
    ['skill', 'подбер|подобра|подходящ|поиск|найти навык|какой навык|каталог|скилл'],
    ['problem', 'ошиб|не работа|не могу|не получа|не уда[её]тся']
  ].map(([key, pattern]) => [key, new RegExp(pattern)]);
  const topics = {timeout:'expired', denied:'access', download:'report', diagnostic:'check',
    clipboard:'copy', shortcuts:'quick', saved:'favorites', history:'recent', review:'publish',
    edition:'version', file:'upload', login:'connect', definition:'basics', first:'start',
    notes:'meeting', chat:'use', skill:'find'};
  const normalize = s => s.toLowerCase().replace(/ё/g, 'е').replace(/\s+/g,' ').trim();
  function intent(value) {
    const text = normalize(value);
    const tags = signals.filter(([,re]) => re.test(text)).slice(0,5).map(([name]) => name);
    const choices = tags.map(tag => topics[tag]).filter(Boolean);
    return {tags, choices, topic: choices[0] || 'other'};
  }

  // A hint boosts an item only if the caller's current catalogue contains it.
  const shortcuts = [
    ['akmetron-stale-deals', /(?:завис|застря|просроч|без движ|засто|стоят на месте|застыв|давно).{0,30}сдел|сдел.{0,35}(?:завис|застря|просроч|без движ|стоят на месте|давно)/],
    ['akmetron-stale-leads', /завис.{0,15}лид|лид.{0,15}завис/],
    ['akmetron-contract-diff', /(?:сравн|свер|разниц|отлич|поменя|измен|верс).{0,18}договор(?!енн)|договор(?!енн).{0,20}(?:измен|верс|сравн|свер)/],
    ['akmetron-quotation-check', /ткп|коммерческ.{0,8}предложен/],
    ['meeting-protocol', /протокол|совещани|итог.{0,14}(встреч|созвон)|договоренност|поручени/],
    ['akmetron-meeting-email', /письм.{0,20}(встреч|созвон)/],
    ['akmetron-it-ticket', /заявк.{0,14}(?:ит|поддерж)|в ит|в поддержку|принтер/],
    ['akmetron-supplier-shortlist', /поставщик/],
    ['akmetron-job-description', /ваканси/],
    ['plain-language-doc', /прост.{0,8}язык|упрост.{0,12}документ/]
  ];
  function ranked(text, state) {
    const words = [...new Set(text.match(/[а-яa-z0-9]{4,}/g) || [])]
      .filter(word => !/^(?:могу|можно|нуж|надо|подска|помог|хочу|показ|сдела|карточ|платформ|найти|навык|запрос|скилл|чтобы|подб|како)/.test(word));
    const hints = new Set(shortcuts.filter(([, re]) => re.test(text)).map(([id]) => id));
    const exact = state.items.filter(i => hints.has(i.id) && i.prompt);
    // A concrete task should not be diluted by generic title overlaps.
    return (exact.length ? exact : state.items).map(item => {
      const title = normalize([item.title, item.action].filter(Boolean).join(' '));
      const hit = words.filter(word => title.includes(word.length > 5 ? word.slice(0,-2) : word)).length;
      const weight = hit * 10 + (hints.has(item.id) && item.prompt ? 60 : 0);
      const score = weight && weight + (state.favorites.includes(item.id) ? 2 : 0) +
         (state.recent.includes(item.id) ? 1 : 0);
      return {item,score};
    }).filter(row => row.score > 0).sort((a,b) => b.score - a.score).slice(0,3).map(row => row.item);
  }
  if (typeof document === 'undefined') {
    if (typeof module !== 'undefined') module.exports = {intent, ranked, normalize, topics};
    return;
  }
  const host = document.getElementById('ak-help');
  if (!host) return;
  const get = selector => host.querySelector(selector);
  const dialog = get('dialog'), input = get('textarea'), launch = get('[data-launch]');
  const view = get('[data-view]'), index = get('[data-index]'), result = get('[data-result]');
  const status = get('[role=status]'), scroll = get('.ah-scroll');
  const personal = '/platforma/skills/personal';
  const connection = document.querySelector('[data-connection-state]')?.dataset.connectionState;
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  function action(label, fn, cls) {
    const node = el('button',label,cls);
    node.type = 'button';
    node.addEventListener('click',fn);
    return node;
  }
  let pending;
  function reset() {
    pending?.abort();
    pending = null;
    status.textContent = '';
    view.hidden = true;
    index.hidden = false;
    result.replaceChildren();
    scroll.scrollTop = 0;
  }
  function show() {
    index.hidden = true;
    view.hidden = false;
    scroll.scrollTop = 0;
  }
  function instruction(key) {
    const tip = get('template[data-tip="' + key + '"]') || get('template[data-tip="other"]');
    result.append(tip.content.cloneNode(true));
    const home = result.querySelector('a[href="/admin"]');
    if (home && document.querySelector('.nav-link[href="/admin?view=tasks"]')) {
      home.href = '/admin?view=tasks';
    }
    if (key === 'quick' && document.querySelector('#ak-setup:not([hidden])')) {
      result.querySelector('a').replaceWith(action('Настроить быстрый старт', () => {
        dialog.close();
        document.getElementById('ak-setup').click();
      }, 'ah-link'));
    }
    if (key === 'check' && connection) {
      const ok = connection === 'received';
      result.querySelector('h3').textContent = ok ? 'Личное подключение подтверждено' : 'Ждём ответ от вашего чата';
      result.querySelector('p').textContent = ok
        ? 'Запрос с этой меткой дошёл под вашей учётной записью. Разрешённые инструменты перечислены на странице проверки. Для другого чата нужна отдельная проверка.'
        : 'Под этой учётной записью запрос с текущей меткой пока не найден. Отправьте готовый запрос в чат с личным MCP и нажмите «Обновить результат». Через 15 минут понадобится новая метка.';
      result.querySelector('a').replaceWith(action('Вернуться к результату', () => dialog.close(), 'ah-link'));
    }
    if (key === 'find') input.focus();
  }

  async function catalogue(signal) {
    const res = await fetch(personal, {credentials:'same-origin', mode:'same-origin', cache:'no-store',
      redirect:'error', referrerPolicy:'no-referrer', headers:{'X-Platforma-Workspace':'1'}, signal});
    if (!res.ok) throw Error('catalogue');
    return res.json();
  }
  async function askModel(match, signal) {
    // Whitelist on the server as well. Never send text, skill names or employee identifiers.
    const response = await fetch('/platforma/help/ask', {
      method:'POST', credentials:'same-origin', mode:'same-origin', cache:'no-store',
      referrerPolicy:'no-referrer', redirect:'error', signal,
      headers:{'Content-Type':'application/json','X-Platforma-Help':'1'},
      body:JSON.stringify({page:host.dataset.area, signals:match.tags})
    });
    if (!response.ok) return null;
    const {topic} = await response.json();
    return match.choices.includes(topic) ? topic : null;
  }

  function card(item, state) {
    const node = el('article', '', 'ah-card');
    const label = state.favorites.includes(item.id) ? 'Избранное' :
      state.recent.includes(item.id) ? 'Недавние' : item.topic;
    node.append(el('small',label), el('strong', item.title));
    if (item.outcome) node.append(el('p',item.outcome));
    if (item.prompt && item.materials) {
      const prep = el('details');
      prep.append(el('summary', 'Что подготовить и проверить'),el('p',item.materials));
      if (item.check) prep.append(el('p',item.check));
      node.append(prep);
    }
    const row = el('div','','ah-actions');
    const link = el('a','Открыть карточку');
    link.href = '/platforma/skills/view?id=' + encodeURIComponent(item.id);
    row.append(link);
    if (item.prompt) {
      const field = el('textarea');
      field.readOnly = true;
      field.setAttribute('aria-label','Запрос для ИИ');
      field.hidden = true;
      field.value = item.prompt;
      const feedback = el('div','','ah-feedback');
      feedback.setAttribute('role','status');
      const copy = action('Скопировать запрос', async () => {
        copy.disabled = true;
        field.hidden = false;
        field.className = 'ah-invisible';
        let ok = false;
        try { ok = await window.akCopyPrompt(field, copy, feedback); }
        finally { copy.disabled = false; }
        if (!ok) {
          field.className = 'ah-manual';
          field.focus();
          field.select();
          return;
        }
        field.hidden = true;
        try {
          const saved = await fetch(personal, {method:'POST', credentials:'same-origin', mode:'same-origin',
            redirect:'error', referrerPolicy:'no-referrer', keepalive:true,
            headers:{'Content-Type':'application/json','X-Platforma-Workspace':'1'},
            body:JSON.stringify({action:'recent',ids:[item.id],csrf:state.csrf})});
          if (!saved.ok) throw Error('history');
        } catch { feedback.textContent += ' Список недавних обновить не удалось.'; }
      }, 'ah-copy');
      row.prepend(copy);
      node.append(row,field,feedback);
    } else {
      node.append(el('p','Загруженный навык. Проверьте автора и инструкцию перед применением.'),row);
    }
    return node;
  }
  async function answer(key, value = '') {
    reset();
    show();
    const controller = new AbortController();
    const signal = controller.signal;
    pending = controller;
    let message = '';
    const text = normalize(value);
    const match = intent(text);
    if (!key) {
      key = match.topic;
      // Model selection is optional. A failure never sends a question elsewhere.
      if (host.dataset.model === '1' && match.choices.length > 1 && !['access','expired'].includes(key)) {
        status.textContent = 'Подбираю инструкцию…';
        const model = new AbortController();
        const abortModel = () => model.abort();
        signal.addEventListener('abort',abortModel,{once:true});
        const deadline = setTimeout(abortModel, 5200);
        try {
          const selected = await askModel(match,model.signal);
          if (selected) key = selected;
          else message = 'Показываю встроенную подсказку.';
        } catch { message = 'Показываю встроенную подсказку.'; }
        finally { clearTimeout(deadline); signal.removeEventListener('abort',abortModel); }
        if (pending !== controller) return;
      }
    }
    const list = key === 'favorites' || key === 'recent';
    const needsSkills = list || ['meeting','find','other'].includes(key);
    if (needsSkills) {
      status.textContent = 'Проверяю доступные навыки…';
      const deadline = setTimeout(() => controller.abort(), 8000);
      try {
        const state = await catalogue(signal);
        if (signal.aborted) return;
        let hits;
        if (list) {
          const byId = new Map(state.items.map(i => [i.id,i]));
          hits = state[key].map(id => byId.get(id)).filter(Boolean).slice(0,3);
        } else {
          hits = ranked(key === 'meeting' && !text ? 'протокол' : text,state);
        }
        if (hits.length && !list) {
          result.append(el('h3',hits.length === 1 ? 'Подходящий навык' : 'Подходящие навыки'));
          result.append(el('p',key === 'meeting' ? 'Добавьте к запросу разрешённые заметки. В ответе проверьте решения, сроки и ответственных.'
            : 'Откройте карточку или скопируйте запрос и вставьте его в Коворк/Код.'));
        } else {
          instruction(key === 'meeting' ? 'find' : key);
          if (list && !hits.length) result.append(el('p','Этот список пока пуст.'));
        }
        hits.forEach(item => result.append(card(item,state)));
        if (hits.length) result.append(el('small','Источник — ваш каталог навыков','ah-source'));
      } catch {
        if (pending !== controller) return;
        result.replaceChildren(el('h3','Не удалось получить каталог'),el('p','Проверьте вход в Платформу и доступ к навыкам. Обновите страницу и повторите вопрос.'));
        const link = el('a','Мой доступ','ah-link');
        link.href = '/join';
        result.append(link);
      } finally { clearTimeout(deadline); }
    } else {
      instruction(key);
      if (key === 'check' && connection) {
        result.append(el('small','Источник — результат на этой странице','ah-source'));
      } else {
        const source = el('a','Источник — памятка Платформы','ah-source');
        source.href = '/platforma/how-it-works#topic-' + key;
        if (host.dataset.area === 'guide') source.addEventListener('click', () => dialog.close());
        result.append(source);
      }
    }
    status.textContent = message;
    pending = null;
    scroll.scrollTop = 0;
  }
  function submit() {
    const value = input.value.trim();
    if (value.length < 2) {
      status.textContent = 'Напишите, что хотите сделать.';
      input.focus();
      return;
    }
    input.value = '';
    answer(null,value);
  }
  if (host.dataset.area === 'guide') {
    function reveal() {
      const item = document.getElementById(location.hash.slice(1));
      if (item?.matches('.guide-topic')) {
        item.open = true;
        item.scrollIntoView({block:'center'});
      }
    }
    window.addEventListener('hashchange',reveal);
    reveal();
  }
  const frame = document.getElementById('bitrix-frame-status');
  const ready = () => { launch.hidden = !!frame && frame.dataset.state !== 'ready'; };
  if (frame) new MutationObserver(ready).observe(frame, {attributes:true, attributeFilter:['data-state']});
  ready();
  launch.addEventListener('click', () => {
    reset();
    dialog.showModal();
  });
  get('[data-close]').addEventListener('click', () => dialog.close());
  get('[data-back]').addEventListener('click', () => {reset();get('[data-choice]').focus();});
  host.querySelectorAll('[data-choice],[data-list]').forEach(node => {
    node.addEventListener('click', () => answer(node.dataset.choice || node.dataset.list));
  });
  get('[data-ask]').addEventListener('click', submit);
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); }
  });
  dialog.addEventListener('close', () => { reset(); input.value = ''; });
  dialog.addEventListener('click', e => {
    if (e.target !== dialog) return;
    const r=dialog.getBoundingClientRect();
    if (e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom) dialog.close();
  });
  window.addEventListener('pagehide', () => { reset(); input.value=''; if (dialog.open) dialog.close(); });
})();
