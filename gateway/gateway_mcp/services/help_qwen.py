"""Local-only intent selection for the employee help panel. Never send page data."""
import asyncio
import json
import os
import re
import time
from collections import deque
from threading import Lock

import httpx

# Direct Docker bridge to the internal SSH forward. No DNS, discovery, URL input,
# cloud proxy or secondary provider. Not shared with the general LLM API.
def endpoint():
    port = os.getenv("GATEWAY_HELP_QWEN_PORT", "")
    if not re.fullmatch(r"[1-9][0-9]{3,4}", port) or not 1024 <= int(port) <= 65535:
        return None
    return f"http://172.17.0.1:{port}/v1/chat/completions"


MODEL = "qwen4-35b-a3b"
PAGES = {
    "overview": "Рабочие задачи", "skills": "Каталог навыков", "guide": "Как это работает",
    "connection": "Проверить подключение", "card": "Карточка навыка",
    "drafts": "Мои черновики и версии", "upload": "Загрузить навык",
}
# Topic, approved short answer, fixed internal destination and button label.
TOPICS = {
    "start": ("С чего начать?",
             "Опишите задачу в поиске на главной или выберите карточку быстрого старта. Откройте её и проверьте, что нужно подготовить. Скопируйте запрос и вставьте в Коворк/Код.",
             "/admin", "Рабочие задачи"),
    "basics": ("Что такое MCP и навык?",
             "MCP связывает ваш чат с разрешёнными ресурсами компании. Навык даёт помощнику инструкцию. Открытие карточки и копирование текста ничего не запускают.",
             "/platforma/how-it-works", "Как это работает"),
    "find": ("Подобрать навык для задачи",
             "Напишите, что хотите получить. Например, «найти зависшие сделки» или «сравнить два договора». Я подберу доступные карточки. Работу по запросу выполнит ваш подключённый чат.",
             "/platforma/skills", "Весь каталог"),
    "meeting": ("Как собрать протокол встречи?",
             "Скопируйте запрос для протокола и вставьте его в подключённый чат. Добавьте разрешённые заметки. В ответе проверьте решения, сроки и ответственных.",
             "/platforma/skills", "Открыть каталог"),
    "use": ("Куда вставить запрос?",
             "В карточке посмотрите, что понадобится, и скопируйте запрос в Коворк/Код. Для задания с шаблоном попросите помощника получить полный пакет через MCP. Если клиент не умеет сохранять файлы, нажмите «Скачать ZIP» в карточке и распакуйте архив целиком.",
             "/platforma/skills", "Выбрать навык"),
    "copy": ("Что делать, если текст не копируется?",
             "Откройте карточку, нажмите «Скопировать запрос». Если браузер запретил копирование, скопируйте выделенный текст вручную с помощью Ctrl+C или ⌘C. На телефоне удерживайте выделение и выберите «Копировать».",
             "/platforma/skills", "Перейти к карточкам"),
    "favorites": ("Как работает избранное?",
             "Нажмите звезду рядом с навыком. Он сохранится в вашем профиле. Повторное нажатие убирает его из списка. Звезда не меняет права коллег.",
             "/platforma/skills?section=favorites", "Открыть избранное"),
    "recent": ("Где недавние навыки?",
             "Здесь собраны 12 последних навыков, которые вы открывали или для которых копировали запрос в панели. Повторное открытие поднимает карточку наверх. Это не история ваших чатов.",
             "/platforma/skills?section=recent", "Показать недавние"),
    "quick": ("Как настроить быстрый старт?",
             "На странице «Рабочие задачи» нажмите «Настроить» у быстрого старта. Снимите отметку с одной задачи, выберите замену и сохраните три карточки. «Вернуть стандартные» сбрасывает только этот выбор.",
             "/admin", "Открыть рабочие задачи"),
    "upload": ("Как загрузить свой навык?",
             "В каталоге нажмите «Загрузить навык». Выберите Markdown или ZIP с SKILL.md и укажите название. Уберите секреты и личные данные. Сохраните черновик и отправьте на проверку.",
             "/platforma/skills/upload", "Открыть загрузку"),
    "publish": ("Почему коллеги не видят мой навык?",
             "В «Моих черновиках и версиях» проверьте статус. Черновик видят автор и владелец. Отправьте готовый вариант на проверку. После публикации владельцем он появится в общем каталоге.",
             "/platforma/skills/manage", "Мои черновики и версии"),
    "version": ("Как обновить навык?",
             "В карточке своего навыка откройте «Управлять версиями». Сохраните новый черновик и отправьте его на проверку. Пока он проходит проверку, доступна предыдущая публикация.",
             "/platforma/skills/manage", "Найти свои версии"),
    "connect": ("Как подключить ИИ-приложение?",
             "В Коворк/Код откройте «Коннекторы» и проверьте, включён ли «Акметрон — общие навыки» в этом сеансе. Для личного подключения добавьте удалённый сервер https://platforma.akmetron.ru/mcp и выберите OAuth. Войдите через akmetron.bitrix24.ru под своей учётной записью.",
             "/platforma/how-it-works", "Инструкция по подключению"),
    "check": ("Как проверить подключение?",
             "Для общих навыков в Коворк/Код скопируйте запрос проверки каталога в чат. Число навыков и номер проверки придут в ответе. Для проверки личных прав выберите «Проверить личное подключение», отправьте запрос с меткой в чат с личным MCP и нажмите «Обновить результат».",
             "/platforma/connection", "Проверить подключение"),
    "expired": ("Метка проверки истекла",
             "Метка действует 15 минут. Начните новую проверку, скопируйте весь новый запрос в свой чат и дождитесь ответа. Вернитесь в Платформу и обновите результат.",
             "/platforma/connection?mode=personal", "Начать новую проверку"),
    "report": ("Как скачать результат проверки?",
             "Результат проверки общих навыков остаётся в чате. Для отчёта о личном доступе откройте личную проверку, нажмите «Подготовить файл (.txt)» и скачайте файл по появившейся ссылке. Перед передачей проверьте содержимое.",
             "/platforma/connection?mode=personal", "Открыть проверку"),
    "access": ("Почему доступ закрыт?",
             "Сверьте учётную запись в разделе «Мой доступ». Убедитесь, что в чате подключён личный профиль. Если отказ повторяется, сообщите администратору название раздела и время ошибки. Пароли и коды передавать не нужно.",
             "/join", "Мой доступ"),
    "other": ("Уточните, что хотите сделать",
             "Я помогаю с Платформой и подбираю навыки. Спросите, например, «как опубликовать навык» или «как сравнить договоры». Для работы с файлами и данными используйте подключённый чат.",
             "/platforma/how-it-works", "Как это работает"),
}

# Browser and model exchange only small, closed vocabularies. No user-supplied strings
# are interpolated in prompts, including accepted enum spellings.
SIGNALS = {
    "first": "начало работы",
    "definition": "объяснение терминов",
    "skill": "поиск навыка",
    "notes": "итоги совещания",
    "clipboard": "копирование текста",
    "chat": "применение в чате",
    "saved": "личные отметки",
    "history": "недавно открытые навыки",
    "shortcuts": "настройка главной",
    "file": "загрузка файла",
    "review": "видимость для коллег и публикация",
    "edition": "обновление версии",
    "login": "вход и адрес сервера",
    "diagnostic": "проверка связи с чатом",
    "timeout": "истекла метка проверки",
    "download": "скачивание отчёта",
    "denied": "ограничения доступа",
    "problem": "возникла проблема",
}


def valid(signals):
    return (isinstance(signals, list) and 1 <= len(signals) <= 5
            and all(isinstance(s, str) and s in SIGNALS for s in signals)
            and len(set(signals)) == len(signals))


def payload(page, signals):
    if not isinstance(page, str) or page not in PAGES or not valid(signals):
        raise ValueError("invalid help request")
    options = "\n".join(f"{key} — {v[0]}" for key, v in TOPICS.items() if key != "other")
    context = {"раздел": PAGES[page], "признаки": [SIGNALS[key] for key in SIGNALS if key in signals]}
    return {
        "model": MODEL, "temperature": 0, "max_tokens": 12, "stream": False,
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {"role": "system", "content": (
                "Выбери одну инструкцию по признакам задачи и разделу приложения. "
                "Конкретная проблема важнее общей темы. Ответь только английским ключом "
                "из списка, без объяснений. Если выбора нет, ответь other.\n" + options)},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ]
    }


def topic_for(data):
    if not isinstance(data, dict) or data.get("model") != MODEL:
        raise ValueError("model mismatch")
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("invalid response")
    message = choices[0].get("message")
    if (choices[0].get("finish_reason") != "stop" or not isinstance(message, dict)
            or message.get("role") != "assistant" or message.get("tool_calls") or message.get("function_call")):
        raise ValueError("invalid choice")
    text = message.get("content")
    if not isinstance(text, str) or text.strip() not in TOPICS:
        raise ValueError("invalid topic")
    return text.strip()


class Limits:
    """One bounded per-process budget. Do not retain questions or responses."""
    def __init__(self):
        self.lock = Lock()
        self.recent = deque()
        self.busy = 0

    def begin(self, subject):
        with self.lock:
            now = time.monotonic()
            while self.recent and self.recent[0][0] <= now - 60:
                self.recent.popleft()
            if self.busy >= 2 or len(self.recent) >= 30 or sum(s == subject for _, s in self.recent) >= 6:
                return False
            self.recent.append((now, subject))
            self.busy += 1
            return True

    def end(self):
        with self.lock:
            self.busy -= 1


_budget = Limits()


async def _select(url, body):
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                 timeout=httpx.Timeout(10, connect=2)) as client:
        async with client.stream("POST", url, json=body, headers={"Accept-Encoding": "identity"}) as res:
            if (res.status_code != 200 or res.headers.get("content-encoding", "identity") != "identity"
                    or res.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"):
                return None
            buf = bytearray()
            async for chunk in res.aiter_raw():
                if len(buf) + len(chunk) > 16384:
                    return None
                buf.extend(chunk)
            return topic_for(json.loads(buf))


async def classify(subject, page, signals):
    body = payload(page, signals)
    url = endpoint()
    if not url or not _budget.begin(subject):
        return None
    try:
        return await asyncio.wait_for(_select(url, body), timeout=4)
    except (asyncio.TimeoutError, httpx.HTTPError, ValueError, RecursionError):
        return None
    finally:
        _budget.end()
