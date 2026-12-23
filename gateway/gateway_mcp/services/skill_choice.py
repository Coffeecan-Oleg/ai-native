"""Clarify the desired output using only published, already authorised rows."""
import re
from gateway_mcp.services.text_search import SearchQuery, WORDS

MEETING = {
    "meeting-protocol": "Протокол для команды",
    "akmetron-meeting-email": "Письмо клиенту",
    "akmetron-crm-summary": "Текст для карточки CRM",
}
SALES = {
    "akmetron-funnel": "Разбор воронки",
    "akmetron-sales-dashboard": "Наглядный отчёт",
    "akmetron-sales-forecast": "Прогноз продаж",
}
LABELS = {**MEETING, **SALES}


def eligible(row):
    return (row.get("origin", "bundled") == "bundled"
            and row.get("publication_state", "published") == "published")


def desired(question):
    """Classify a small set of collisions. Return () for ordinary ranked search."""
    if not question.text or question.identifier or question.required - {"акметрон"}:
        return ()
    words = WORDS.findall(question.text)

    def has(*prefixes):
        return any(w.startswith(prefixes) for w in words)

    if has("встреч", "созвон", "совещан", "переговоры", "переговоров", "переговорах", "планерк"):
        # A meeting alone is not a request for notes (e.g. booking a room).
        summary = has("итог", "результат", "резюм", "заметк", "оформ", "конспект", "зафикс", "саммари")
        if not (summary or has("протокол", "письм", "follow", "поручен", "решени", "договорен", "запис", "выпиш", "фоллоу")):
            return ()
        if has("перенес", "перенос", "брони", "заброни", "назначить", "приглашен", "календар"):
            return ()
        protocol = has("протокол")
        email = has("письм", "email", "follow", "фоллоу")
        crm = has("crm", "срм", "битрикс", "карточк", "сделк")
        # A direct instruction about the output outweighs incidental context.
        if protocol or email:
            crm = crm and bool(re.search(r"\b(?:и|или|либо)\s+(?:текст\s+)?(?:в |для )?(?:crm|срм|карточк|сделк)", question.text))
        elif not crm:
            email = has("клиенту", "заказчику", "партнеру", "покупателю", "адресату") or bool(
                re.search(r"\bдля (клиента|заказчика|партнера|покупателя)\b", question.text))
            protocol = not email and has("поручен", "задач", "протокол", "ответствен", "решени",
                                          "команд", "коллег", "договорен", "срок")
        chosen = tuple(k for k, found in zip(MEETING, (protocol, email, crm)) if found)
        return chosen or tuple(MEETING)
    if has("продаж") and has("отчет", "аналитик", "сводк", "анализ"):
        targets = (has("воронк", "конверси"), has("дашборд", "график", "интерактив", "наглядн"),
                   has("прогноз", "будущ", "ожидаем"))
        chosen = tuple(k for k, found in zip(SALES, targets) if found)
        if chosen:
            return chosen
        if not has("план", "отклонен", "канал", "прибыл", "реклам", "причин", "потер", "проигр", "данн"):
            return tuple(SALES)
    return ()


def refine(question, rows, ranked):
    """Disambiguate after filtering; never replace an exact ID or title."""
    names = desired(question)
    if not names or any(question.text in (r["name"].casefold(), r["title"].casefold().replace("ё", "е"))
                        for r in ranked):
        return ranked
    available = {r["name"]: r for r in rows if eligible(r)}
    choices = [available[name] for name in names if name in available]
    # Do not silently substitute a different output for an unavailable one.
    if not choices:
        return [r for r in ranked if r["name"] not in LABELS]
    # Keep other matches accessible, including independent employee variants.
    return choices + [r for r in ranked if r["name"] not in LABELS]


def clarification(query, rows):
    """Options must be scoped again after UI category/author filters."""
    query = SearchQuery(query)
    names = desired(query)
    if len(names) < 2 or any(query.text in (r["name"].casefold(), r["title"].casefold().replace("ё", "е"))
                            for r in rows):
        return {}
    options = []
    for row in rows:
        key = row["name"]
        if key in names and eligible(row):
            options.append({"label": LABELS[key], "title": row["title"], "id": key})
    if len(options) < 2:
        return {}
    return {"clarification": {
        "question": "Что подготовить по итогам встречи?" if names[0] in MEETING else "Что показать по продажам?",
        "options": options,
        "next_step": "Задай один вопрос и предложи только эти варианты. Дождись выбора. "
                     "Затем прочитай выбранную инструкцию целиком. Не выбирай первый вариант за человека.",
    }}
