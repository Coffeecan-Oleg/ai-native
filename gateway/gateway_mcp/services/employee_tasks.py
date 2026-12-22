"""Reviewed employee scenarios for published skills. Never a source of catalogue rows."""
from dataclasses import dataclass

from gateway_mcp.services.text_search import WORDS


@dataclass(frozen=True)
class Scenario:
    action: str
    question: str
    materials: str
    prompt: str
    check: str
    contexts: tuple[str, ...]
    intentions: tuple[str, ...]
    exact_contexts: tuple[str, ...] = ()
    qualified_action: tuple[tuple[str, ...], tuple[str, ...]] | None = None

    def matches(self, words):
        # A domain word alone ("гарантия", "встреча") is too ambiguous.
        if not (words.intersection(self.exact_contexts) or any(word.startswith(self.contexts) for word in words)):
            return False
        if any(word.startswith(self.intentions) for word in words):
            return True
        return bool(self.qualified_action and all(
            any(word.startswith(forms) for word in words) for forms in self.qualified_action))


SCENARIOS = {
    'akmetron-quotation-check': Scenario(
        'Проверить предложение поставщика', 'Сравни требования закупки с предложением поставщика',
        'Список требований закупки и текст предложения поставщика.',
        'Сопоставь каждое требование закупки с предложением. Для каждого пункта приведи цитату, отметь, что подтверждено и чего не хватает. Составь вопросы поставщику.',
        'У каждого обязательного требования есть подтверждающая цитата или пометка о пропуске. Если гарантия обязательна, а срок не указан, этот пункт должен остаться открытым.',
        ('предложен', 'ткп'), ('закуп', 'гарант', 'комплект', 'требован'),
        qualified_action=(('поставщик',), ('сравн', 'свер', 'провер'))),
    'meeting-protocol': Scenario(
        'Собрать протокол встречи', 'Собери договорённости после встречи',
        'Заметки или расшифровка встречи.',
        'Подготовь протокол по моим заметкам. Перечисли решения, поручения, ответственных и сроки. Если срок или ответственный не назван, пометь это явно.',
        'Каждое поручение можно сверить с заметками. Указаны только те люди и даты, которые участники действительно назвали.',
        ('встреч', 'совещан', 'созвон'), ('протокол', 'договорен', 'поручен', 'решени', 'ответствен')),
    'akmetron-it-ticket': Scenario(
        'Оформить обращение в ИТ', 'Помоги составить заявку в ИТ',
        'Какой сервис или устройство затронуты, когда началась проблема и чему она мешает.',
        'Подготовь текст обращения в ИТ. Отдельно укажи симптом, время начала и влияние на работу. Если данных мало, задай уточняющий вопрос. Оставь текст черновиком.',
        'Коллега из поддержки сможет понять, что произошло и кому это мешает. Перед отправкой проверь время и описание симптома.',
        ('поддержк', 'техподдерж', 'принтер', 'helpdesk'), ('заявк', 'обращен', 'ошибк', 'работа', 'печата'), ('ит',)),
    'akmetron-contract-diff': Scenario(
        'Сравнить договоры', 'Сравни две версии договора',
        'Две версии документа с пометками, какая из них новая.',
        'Сравни версии по пунктам. Покажи, что изменилось в обязательствах, сроках, стоимости и ответственности. Укажи номера пунктов.',
        'У каждого изменения есть ссылка на исходный пункт. Спорные условия передайте юристу.',
        ('договор', 'контракт'), ('редакц', 'изменен', 'верс', 'отлич')),
    'akmetron-stale-deals': Scenario(
        'Найти зависшие сделки', 'Какие сделки давно стоят без движения',
        'Список сделок с этапами, датами и вашей нормой времени для каждого этапа.',
        'Определи сделки с превышением срока и предложи следующий шаг по каждой. Отметь пропуски в данных.',
        'Проверьте даты, пороги и исключение закрытых сделок.',
        ('сделк',), ('завис', 'движен', 'застр', 'просроч')),
    'akmetron-meeting-email': Scenario(
        'Написать письмо после встречи', 'Составь письмо по итогам встречи',
        'Заметки, адресат и цель письма.',
        'Составь черновик письма по итогам встречи. Раздели решения и открытые вопросы, перечисли следующие шаги. Ничего не отправляй.',
        'Сверьте получателя, договорённости и сроки с заметками.',
        ('встреч', 'совещан', 'созвон'), ('письм', 'email')),
    'akmetron-supplier-shortlist': Scenario(
        'Подобрать поставщиков', 'Помоги найти поставщиков оборудования',
        'Тип оборудования, регион, требования и допустимые источники информации.',
        'Составь список кандидатов. Укажи источник сведений и что ещё нужно подтвердить у поставщика.',
        'Сверьте источники. Отсутствие цены или срока поставки должно быть явно обозначено.',
        ('поставщик',), ('подбер', 'найт', 'найд', 'подобра')),
    'akmetron-job-description': Scenario(
        'Описать вакансию', 'Подготовь описание вакансии',
        'Должность, задачи, необходимые навыки и согласованные условия работы.',
        'Составь описание вакансии. Отдели обязательные требования от желательных. Уточни, каких условий не хватает.',
        'Сверьте условия, обязанности и требования с заявкой на подбор.',
        ('ваканс',), ('описан', 'состав', 'подгот', 'текст')),
    'akmetron-complaints': Scenario(
        'Разобрать жалобу', 'Кому передать жалобу клиента',
        'Обезличенный текст обращения и правила распределения заявок.',
        'Определи тему и срочность обращения, предложи ответственный отдел и объясни выбор.',
        'Сверьте срочность с правилами отдела и убедитесь, что ответ не содержит лишних данных.',
        ('жалоб', 'претензи'), ('разобр', 'переда', 'распредел', 'классиф')),
    'plain-language-doc': Scenario(
        'Упростить документ', 'Перепиши документ простыми словами',
        'Исходный документ и пояснение, кто будет его читать.',
        'Перепиши текст понятным языком. Сохрани факты, исключения и ограничения. Отдельно укажи неоднозначные фразы.',
        'Сверьте числа, даты, обязательства и исключения с оригиналом.',
        ('текст', 'документ', 'отчет'), ('понят', 'упрост', 'просты')),
}


def scenario_for(row):
    # An uploaded or unpublished row must never inherit curated content just by sharing an ID.
    if row.get('origin', 'bundled') == 'bundled' and row.get('publication_state', 'published') == 'published':
        return SCENARIOS.get(row['name'])


def task_words(question):
    return set(WORDS.findall(question.text)) if not question.identifier and not question.required else set()


# Stable slugs are part of saved catalogue links. Category is a presentation hint,
# never a permission, publication state or a claim that a skill was reviewed.
TOPICS = {
    'sales': ('Продажи', 'Сделки, воронка и клиенты'),
    'market': ('Рынок и стратегия', 'Гипотезы и конкуренты'),
    'docs': ('Документы и встречи', 'Протоколы, письма и отчёты'),
    'purchase': ('Закупки и договоры', 'ТКП, поставщики и условия'),
    'analytics': ('Аналитика и финансы', 'Прогнозы, данные и планы'),
    'marketing': ('Маркетинг и сервис', 'Отзывы, рассылки и обращения'),
    'people': ('Команда и подбор', 'Вакансии, резюме и обучение'),
    'it': ('ИТ и автоматизация', 'Поддержка, ИИ и навыки'),
    'other': ('Другие задачи', 'Остальные инструкции'),
}

_BUNDLED = {
    'sales': 'crm-summary cross-sell funnel lead-assignment loss-review objections stale-deals stale-leads',
    'market': 'competitors hypothesis-statement',
    'docs': 'design-system meeting-email',
    'purchase': 'contract-diff nda-review purchase-note quotation-check supplier-shortlist',
    'analytics': 'finance-review pipeline-revenue plan-variance sales-dashboard sales-data sales-forecast',
    'marketing': 'channel-cost complaints feedback-monitor feedback-reply invitation-draft lead-plan service-desk',
    'people': 'assignment-review call-coaching job-description resume-evidence',
    'it': 'ai-scenarios it-ticket request-risk skill-design system-guide',
}
_BY_NAME = {'akmetron-' + name: topic for topic, names in _BUNDLED.items() for name in names.split()}
_BY_NAME.update(dict.fromkeys(('meeting-protocol', 'message-format-tg-bitrix', 'datasheet-ru-localizer',
                               'plain-language-doc'), 'docs'))
_HINTS = {
    'purchase': ('закуп', 'поставщик', 'ткп', 'договор', 'контракт', 'nda'),
    'people': ('ваканс', 'кандидат', 'найм', 'резюме', 'персонал'),
    'marketing': ('рассыл', 'unisender', 'маркетинг', 'отзыв', 'реклам', 'жалоб'),
    'market': ('рынок', 'рынк', 'гипотез', 'плацдарм', 'конкурент', 'стратег'),
    'analytics': ('финанс', 'аналитик', 'дашборд', 'прогноз', 'бюджет'),
    'sales': ('продаж', 'сделк', 'лид', 'клиент', 'воронк', 'заказчик', 'crm'),
    'it': ('ии', 'ит', 'mcp', 'техподдерж', 'инцидент', 'приложен', 'навык', 'скилл', 'автоматизац'),
    'docs': ('протокол', 'встреч', 'письм', 'документ', 'отчет', 'текст', 'сообщен'),
}


_PROJECT_TOPICS = {
    'подготовка заявки на проект': 'docs',
    'проверка продуктовой гипотезы по фактам': 'market',
    'разбиение проекта на этапы': 'docs',
    'критический разбор решения': 'analytics',
    'сверка упд и оплат по выписке': 'analytics',
    'проверка и подготовка отчёта excel': 'analytics',
}


def topic_for(row):
    name = row['name']
    if row.get('origin', 'bundled') == 'bundled':
        if name.startswith('market-'):
            return 'market'
        if name.startswith('sales-'):
            return 'sales'
        if name in _BY_NAME:
            return _BY_NAME[name]
    title = row.get('title', '').casefold().strip()
    if title in _PROJECT_TOPICS:
        return _PROJECT_TOPICS[title]
    for field in ('title', 'description'):
        words = WORDS.findall(row.get(field, '').casefold().replace('ё', 'е'))
        for topic, hints in _HINTS.items():
            if any(w == hint or (len(hint) > 2 and w.startswith(hint)) for hint in hints for w in words):
                return topic
    return 'other'
