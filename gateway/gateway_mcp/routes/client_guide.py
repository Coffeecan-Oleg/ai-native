"""Employee connection recipes shared between the web guide and plain text download."""
from html import escape

from gateway_mcp.config import public_url


LOGIN = ('Войдите под своей учётной записью Битрикс24 на akmetron.bitrix24.ru. '
         'Если появится вопрос о черновиках, для готовых навыков выберите «Продолжить без черновиков».')
CHECK = ('Через Платформу Акметрон вызови gateway_access_profile. Скажи, под какой учётной записью '
         'я подключён. Если вызов не выполнен, так и напиши. Ничего не изменяй.')
COMMON = ('Через «Акметрон — общие навыки» вызови company_skill_list без параметров. '
          'Покажи три названия из ответа. Если вызов не выполнен, так и напиши.')
PROBLEM = ('Если видите «Подтверждение недействительно», закройте старые вкладки входа. '
           'Вернитесь в приложение, заново начните вход и завершите его в одной вкладке за 5 минут. '
           'Не обновляйте страницу подтверждения. При повторной ошибке передайте администратору '
           'название приложения, время по Москве, домен и текст ошибки. Не пересылайте ссылки входа, коды и ключи.')
PRIVACY = ('Используйте разрешённый компанией аккаунт. Убедитесь, что доверяете приложению и согласны '
           'с запрашиваемыми правами. Пароль вводите только на странице входа Битрикс24.')
CLAUDE_CMD = 'claude mcp add --transport http --scope user platforma '
SOURCES = {
    'chatgpt': 'https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt',
    'chatgpt-desktop': 'https://learn.chatgpt.com/docs/extend/mcp',
    'cowork': 'https://helpdesk.bitrix24.ru/open/29475182/',
    'cowork-personal': 'https://helpdesk.bitrix24.ru/open/29122946/',
    'claude': 'https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp',
    'claude-code': 'https://code.claude.com/docs/en/mcp',
    'codex': 'https://developers.openai.com/codex/mcp/',
    'vscode': 'https://code.visualstudio.com/docs/agent-customization/mcp-servers',
}


def recipes():
    """key, short name, surface, task, steps, special note"""
    return (
        ('chatgpt', 'ChatGPT', 'В браузере', 'ChatGPT в браузере', (
            'Откройте ChatGPT в рабочем пространстве компании. В «Плагинах» (Plugins) найдите «Платформу Акметрон». Если она уже есть, установите её и перейдите к шагу 4.',
            'Если её нет и у вас есть права, нажмите «+» → Add custom MCP server. В прежнем интерфейсе откройте «Настройки» → «Приложения» → «Создать».',
            'Укажите имя «Платформа Акметрон», вставьте адрес сервера и выберите OAuth. Проверьте предупреждение, затем нажмите Create as a plugin или Scan Tools в прежнем интерфейсе.',
            LOGIN,
            'Дождитесь списка инструментов. Если нужно, нажмите «Установить». В новом чате выберите Платформу через @ или меню инструментов.'),
         'Нет кнопки добавления? В ChatGPT Business подключение создаёт владелец или администратор. В Enterprise и Edu нужен доступ от администратора.'),
        ('chatgpt-desktop', 'ChatGPT', 'На компьютере', 'Приложение ChatGPT', (
            'В настройках приложения (Settings) выберите MCP servers. Если platforma уже есть в списке, откройте её и перейдите к шагу 3.',
            'Нажмите Add server. Назовите сервер platforma, выберите Streamable HTTP и вставьте адрес. Сохраните изменения и нажмите Restart.',
            'Вернитесь в список серверов. Если нужен вход, нажмите Authenticate у platforma.',
            LOGIN,
            'В новом чате введите /mcp и проверьте, что platforma подключена. Затем отправьте запрос ниже.'),
         'Если в вашей версии нет MCP servers, откройте ChatGPT в браузере и выберите инструкцию «ChatGPT · В браузере».'),
        ('cowork', 'Коворк/Код', 'Общие навыки', 'Общие навыки в Коворк/Код', (
            'Для готовых навыков откройте новый чат в приложении Коворк/Код. В меню возможностей выберите «Коннекторы».',
            'Найдите «Акметрон — общие навыки» и включите переключатель «В сеансе». Повторно добавлять сервер не требуется.',
            'Отправьте проверочный запрос ниже. Вы должны увидеть названия из каталога. Если подключение только что появилось, перезапустите приложение и откройте новый чат.'),
         'Встроенный чат в мессенджере может отвечать по статье БЗ. Такой ответ сам по себе не подтверждает подключение к каталогу.'),
        ('cowork-personal', 'Коворк/Код', 'Личный вход', 'Личный доступ в Коворк/Код', (
            'Для работы со своими данными откройте «Коннекторы» в Вайбкоде. Из приложения к настройке ведёт «Добавить MCP-сервер» → «Удалённый (URL)».',
            'Выберите «Свой MCP по адресу» или «Свой коннектор» и «Только для себя». Укажите имя «Платформа Акметрон» и адрес сервера.',
            'Выберите OAuth и нажмите «Проверить соединение» или «Продолжить». Если предлагается только ключ, не вводите пароль и не используйте ключ коллеги.',
            LOGIN,
            'Нажмите «Добавить», вернитесь в приложение и включите личный коннектор в новом чате.'),
         'У общего подключения нет личного профиля. Права на статьи и сделки проверяются для каждого сотрудника отдельно.'),
        ('claude', 'Claude', 'Браузер и Desktop', 'Claude в браузере или на компьютере', (
            'Откройте раздел Connectors. В Team и Enterprise выберите подключение, которое добавил владелец организации. Если его нет, обратитесь к владельцу.',
            'Если можете добавлять подключение сами, нажмите «+ Add» → Add custom connector. Вставьте адрес, нажмите Continue и проверьте название.',
            'Выберите OAuth. Если есть выбор регистрации, укажите Automatic registration (DCR). Нажмите Add, затем Connect.',
            LOGIN,
            'В новом чате откройте «+» → Connectors и включите Платформу.'),
         'Для удалённого сервера в Claude Desktop не требуется править локальный файл конфигурации.'),
        ('claude-code', 'Claude Code', 'Терминал', 'Подключение в Claude Code', (
            'Откройте терминал на компьютере с Claude Code. Скопируйте команду выше и выполните её один раз. Подключение будет доступно вам во всех проектах на этом компьютере.',
            'Запустите claude. Внутри Claude Code введите /mcp, выберите platforma и начните вход (Authenticate).',
            LOGIN,
            'Вернитесь в Claude Code и проверьте через /mcp, что platforma подключена. Отправьте проверочный запрос.'),
         'Если platforma уже есть в списке, сразу откройте /mcp. Повторно выполнять команду добавления не нужно.'),
        ('codex', 'Codex', 'Приложение и CLI', 'Подключение в Codex', (
            'В приложении откройте Settings → MCP servers → Add server. Назовите сервер platforma, выберите Streamable HTTP и вставьте адрес.',
            'Сохраните настройки, нажмите Restart и начните вход у сервера platforma.',
            LOGIN,
            'Откройте новый чат и отправьте запрос ниже. Если используете терминал вместо приложения, выполните команды по очереди и пройдите тот же вход.'),
         'Если сервер уже добавлен, повторите только вход через codex mcp login platforma.'),
        ('vscode', 'VS Code', 'GitHub Copilot', 'Подключение в VS Code', (
            'Откройте палитру команд (Ctrl+Shift+P, на Mac ⌘⇧P). Выполните MCP: Add Server.',
            'Выберите HTTP, вставьте адрес и задайте имя platforma. Сохраните в личных настройках (User или Global).',
            'Откройте MCP: List Servers, выберите platforma и запустите сервер. Убедитесь, что адрес правильный, и пройдите вход.',
            LOGIN,
            'В чате Copilot проверьте, что инструменты platforma включены, и отправьте запрос ниже.'),
         'Если настройка MCP недоступна, проверьте у администратора, разрешены ли внешние серверы в вашей организации.'),
        ('other', 'Другой клиент', 'GigaCode и другие', 'Другие приложения и веб-версии', (
            'Проверьте, поддерживает ли именно ваша версия удалённый MCP по HTTPS и вход OAuth. Посмотрите разделы «Интеграции», «Коннекторы» или MCP.',
            'Если доступен подходящий режим, добавьте удалённый сервер (HTTP или Streamable HTTP). Укажите имя «Платформа Акметрон» и адрес. Выберите OAuth.',
            LOGIN,
            'После возврата включите инструменты Платформы в новом чате и проверьте подключение.'),
         'Если в GigaCode или другом клиенте есть только локальная команда или поле для ключа, остановитесь. Уточните у администратора поддержку вашей версии. Не вставляйте адрес в поле команды.'),
    )


def fields(key, url):
    if key == 'cowork':
        return ()
    if key == 'claude-code':
        return (('Команда для терминала', CLAUDE_CMD + url),)
    return (('Адрес MCP-сервера', url),)


def extra(key, url):
    if key == 'codex':
        return (('Команда добавления', 'codex mcp add platforma --url ' + url),
                ('Команда входа', 'codex mcp login platforma'))
    return ()


def plain_guide():
    url = public_url().rstrip('/') + '/mcp'
    all_steps = ['Как подключить Платформу к чату', PRIVACY]
    for key, name, surface, title, steps, note in recipes():
        all_steps.extend(['', title + ' · ' + surface])
        all_steps.extend(k + ' — ' + v for k, v in fields(key, url))
        all_steps.extend(f'{i}. {item}' for i, item in enumerate(steps, 1))
        all_steps.extend(k + ' — ' + v for k, v in extra(key, url))
        all_steps.append(note)
        if key in SOURCES:
            all_steps.append(SOURCES[key])
    return '\n'.join(all_steps + ['', 'Проверка личного входа', CHECK, 'Проверка общих навыков', COMMON, '', PROBLEM])


def _copy(label, value, rows=1):
    return ('<div class="cg-copy"><label><span>'+escape(label)+'</span>'
            f'<textarea rows="{rows}" readonly spellcheck="false">'+escape(value)+'</textarea></label>'
            '<button type="button" hidden>Копировать</button><small role="status"></small></div>')


def render():
    url = public_url().rstrip('/') + '/mcp'
    menu, options, articles = [], [], []
    for key, name, surface, title, steps, note in recipes():
        target = 'connect-' + key
        menu.append(f'<a href="#{target}"><strong>{escape(name)}</strong><span>{escape(surface)}</span></a>')
        options.append(f'<option value="{target}">{escape(name)} · {escape(surface)}</option>')
        link = (f'<a target="_blank" rel="noopener noreferrer" href="{SOURCES[key]}">Справка сервиса</a>'
                if key in SOURCES else '')
        articles.append(
            f'<article id="{target}"><div class="cg-title"><h3>{escape(title)}</h3>{link}</div>'
            + ''.join(_copy(label, value) for label, value in fields(key, url))
            + '<ol>' + ''.join('<li>'+escape(step)+'</li>' for step in steps) + '</ol>'
            + ''.join(_copy(label, value) for label, value in extra(key, url))
            + '<p class="cg-note">'+escape(note)+'</p>'
            + _copy('Проверочный запрос для чата', COMMON if key == 'cowork' else CHECK, 3)
            + ('<p>Для статей и сделок выберите «Коворк/Код · Личный вход».</p>' if key == 'cowork'
               else '<p>В ответе должна быть ваша учётная запись. Для сверки откройте «Проверить подключение» → «Проверить личное подключение», отправьте запрос с меткой и нажмите «Обновить результат».</p>')
            + '</article>')
    return ('<section class="cg" aria-label="Подключение к чату"><div class="cg-title">'
            '<h2>Как подключить Платформу к чату</h2><a href="/platforma/connection">Проверить подключение</a></div>'
            '<div class="cg-layout"><div class="cg-picker"><label hidden>Выберите приложение'
            '<select>'+''.join(options)+'</select></label>'
            '<nav aria-label="Выберите приложение">'+''.join(menu)+'</nav></div>'
            '<div class="cg-content">'+''.join(articles)+'</div></div>'
            '<details><summary>Что делать, если подтверждение недействительно?</summary><p>'+escape(PROBLEM)+'</p></details>'
            '<p class="cg-privacy">'+escape(PRIVACY)+'</p></section>')
