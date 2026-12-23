"""Evidence of delivery and bounded client checks. No prompt or output text is stored."""
import hashlib
import json
import re

from gateway_mcp.services import company_library, storage_core
from gateway_mcp.services.employee_tasks import SCENARIOS

RECEIPT = re.compile(r"[0-9a-f]{32}")
CHECKS = {
    "meeting-protocol": {
        "decisions": "Решения отделены от открытых вопросов?",
        "owners": "У каждого поручения верный исполнитель или указано, что он не назначен?",
        "dates": "Сроки и зависимости совпадают с заметками, пропущенные даты не придуманы?",
    },
    "akmetron-meeting-email": {
        "recipient": "Получатель и цель письма совпадают с запросом?",
        "promises": "В письме только подтверждённые договорённости?",
        "next": "Следующий шаг понятен, открытые вопросы видны?",
    },
    "akmetron-crm-summary": {
        "facts": "В карточку попадают только факты из заметок?",
        "next": "Следующее действие и ответственный соответствуют заметкам?",
        "draft": "Подготовлен текст без записи в CRM?",
    },
    "akmetron-objections": {
        "terms": "Условия сравнения уточнены или задан конкретный вопрос?",
        "price": "Нет обещаний скидки и неподтверждённых отличий?",
    },
    "sales-target-map-pfo": {
        "product": "Уточнены прибор и задача измерения?",
        "sources": "Приведены основания для выбора заказчиков или явно указано, каких данных нет?",
    },
}


def checklist(skill):
    scenario = SCENARIOS.get(skill)
    criteria = CHECKS.get(skill) or {
        "task": scenario.check if scenario else "Результат соответствует задаче и формату из инструкции?",
        "facts": "Значимые факты сверены с исходными материалами?",
        "gaps": "Пробелы обозначены, вымышленных данных нет?",
    }
    result = {"criteria": criteria, "instruction": (
        "Запроси только недостающие данные. Подготовь черновик в чате. Проверь по каждому пункту. "
        "Оцени эти пункты по шкале yes, no или unknown. При сомнении выбери unknown. "
        "Окончательное решение принимает сотрудник.")}
    if skill == "meeting-protocol":
        result["counts"] = ("Сосчитай поручения (source_tasks и draft_tasks) и открытые вопросы "
                            "(source_questions и draft_questions) в заметках и в черновике. "
                            "Отдельно сосчитай поручения без срока (source_undated и draft_undated). "
                            "«В пятницу» задаёт срок, «после получения» задаёт только зависимость.")
    if scenario:
        result["materials"] = scenario.materials
    return result


def _fingerprint(card):
    fields = [card["id"], card["version"], card["instruction_sha256"], card["total_chars"],
              card.get("inventory_sha256"), (card.get("package") or {}).get("status")]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


def _previous(key, receipt):
    # The receipt is not a credential. Caller has already rechecked current visibility.
    if not RECEIPT.fullmatch(receipt) or not storage_core.postgres_enabled():
        raise ValueError("unverified read")
    with storage_core._connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT payload->'arguments'->'delivery' AS delivery
            FROM audit_events WHERE actor_subject=%s AND system='company-mcp'
              AND event='company_connector_call' AND tool='company_skill_read'
              AND status='ok' AND decision='allow' AND payload->>'channel'='mcp'
              AND created_at>=now()-interval '30 minutes'
              AND payload#>>'{arguments,gateway_request_id}'=%s
            ORDER BY id DESC LIMIT 1""", ("service:company-mcp:" + key, receipt))
        row = cur.fetchone()
    if not row or not isinstance(row["delivery"], dict):
        raise ValueError("unverified read")
    return row["delivery"]


def _verify(key, receipt, card, offset, expected):
    prev = _previous(key, receipt)
    if (prev.get("state") != expected or prev.get("next") != offset
            or prev.get("fingerprint") != _fingerprint(card)
            or not RECEIPT.fullmatch(str(prev.get("first", "")))):
        raise ValueError("unverified read")
    return prev["first"]


def delivery(key, receipt, card, previous):
    """The chain proves consecutive server responses, never model comprehension."""
    offset, next_offset = card["offset"], card["next_offset"]
    if not offset and previous:
        raise ValueError("unexpected previous receipt")
    first = receipt
    if offset and previous:
        first = _verify(key, previous, card, offset, "partial")
    # Keep positional reads usable by older clients. A last page alone is no proof.
    if offset and not previous:
        state = "unverified"
    elif next_offset is not None:
        state = "partial"
    else:
        state = "complete"
    evidence = {"state": state, "first": first, "next": next_offset,
                "fingerprint": _fingerprint(card)}
    info = {"state": state, "execution_confirmed": False}
    if state == "partial":
        info["message"] = "Инструкция получена частично. До выполнения вызови company_skill_read с continue_with."
        info["continue_with"] = {"skill": card["id"], "version": card["version"],
                                 "offset": next_offset, "previous_request_id": receipt}
    elif state == "unverified":
        info["message"] = "Нет подтверждения предыдущих частей. Начни с offset=0 и продолжай по continue_with."
    elif (card.get("package") or {}).get("status") == "incomplete":
        info.update(blocked=True, message="Инструкция выдана, но комплект неполный. Остановись.")
    else:
        info["message"] = "Инструкция выдана целиком. Проверь вложения и исходные данные перед работой."
        card["result_checks"] = checklist(card["id"])
        card["result_checks"]["tool"] = "company_skill_check_result"
        card["result_checks"]["read_request_id"] = receipt
    card["reading"] = info
    return evidence


def review(policy, key, skill, read_request_id, answers, source_tasks=None, draft_tasks=None,
           source_questions=None, draft_questions=None, source_undated=None, draft_undated=None):
    # Fetch the current published material again under the current grant. This
    # internal lookup is not a second employee read and cannot issue a receipt.
    card = company_library.read(policy, skill)
    _verify(key, read_request_id, card, None, "complete")
    if (card.get("package") or {}).get("status") == "incomplete":
        raise ValueError("incomplete package")
    criteria = checklist(skill)["criteria"]
    if (not isinstance(answers, dict) or set(answers) - criteria.keys()
            or any(v not in ("yes", "no", "unknown") for v in answers.values())):
        raise ValueError("invalid checks")
    issues = [label for code, label in criteria.items() if answers.get(code) == "no"]
    pending = [label for code, label in criteria.items() if answers.get(code, "unknown") == "unknown"]
    counts = source_tasks, draft_tasks, source_questions, draft_questions, source_undated, draft_undated
    if any(n is not None and (type(n) is not int or not 0 <= n <= 100000) for n in counts):
        raise ValueError("invalid counts")
    if skill == "meeting-protocol":
        for tasks, undated in ((source_tasks, source_undated), (draft_tasks, draft_undated)):
            if tasks is not None and undated is not None and undated > tasks:
                raise ValueError("inconsistent counts")
        if source_tasks is None or draft_tasks is None:
            pending.append("Сколько поручений в исходных заметках и в черновике?")
        elif source_tasks != draft_tasks:
            issues.append("Число поручений не совпало. Сверь каждое поручение с заметками.")
        if source_questions is None or draft_questions is None:
            pending.append("Сколько открытых вопросов в заметках и в черновике?")
        elif source_questions != draft_questions:
            issues.append("Число открытых вопросов не совпало. Проверь, что осталось решить.")
        if source_undated is None or draft_undated is None:
            pending.append("Сколько поручений без срока в заметках и в черновике?")
        elif source_undated != draft_undated:
            issues.append("Число поручений без срока изменилось. Проверь, откуда взялись или куда пропали сроки.")
    elif any(n is not None for n in counts):
        raise ValueError("unexpected counts")
    status = "revise" if issues else "incomplete" if pending else "ready_for_review"
    messages = {"revise": "Исправь расхождения и повтори проверку.",
                "incomplete": "Не все пункты проверены. Уточни недостающие сведения.",
                "ready_for_review": "По отметкам помощника расхождений нет. Покажи черновик сотруднику для проверки."}
    return {"status": status, "message": messages[status], "issues": issues, "pending": pending,
            "basis": "client_report", "execution_confirmed": False, "employee_approved": False}
