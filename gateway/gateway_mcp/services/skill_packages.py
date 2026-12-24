"""Read-only skill delivery. Approved immutable inputs only. No script runs on Gateway."""
import base64
import hashlib
import io
import json
import re
import stat
import unicodedata
import zipfile
from pathlib import PurePosixPath

from gateway_mcp.services import corporate_skills, skill_library

CHUNK = 24 * 1024
MAX_BYTES = 8 * 1024 * 1024
MAX_FILES = 64
DESCRIPTOR = "skill-package.json"
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,127}")
HASH = re.compile(r"[a-f0-9]{64}")
_RESERVED = re.compile(r"(?i)(?:aux|con|nul|prn|com[1-9]|lpt[1-9])(?:\..*)?")
_MENTION = re.compile(r"(?:\x60|\]\()((?:assets|scripts|references)/[^\x60\n()]{1,210}\.[a-zA-Z0-9]{1,10})(?:\x60|\))")
_LINK = re.compile(r"\]\((?:\./)?([^():?#\n ]{1,210}\.[a-zA-Z0-9]{1,10})(?:#[^)]*)?\)")


def filename(value):
    path = skill_library.safe_path(value)
    for part in path.parts:
        if part.rstrip(" .") != part or _RESERVED.fullmatch(part) or any(c in part for c in '<>"|?*'):
            raise ValueError("Недопустимое имя файла в пакете.")
    if not path.parts:
        raise ValueError("Пустой путь.")
    return path


def validate_paths(names):
    if not 1 <= len(names) <= MAX_FILES or "SKILL.md" not in names:
        raise ValueError("Проверьте наличие SKILL.md и число файлов.")
    unique = set()
    for name in names:
        filename(name)
        key = unicodedata.normalize("NFC", name).casefold()
        if key in unique:
            raise ValueError("Имена файлов совпадают без учёта регистра.")
        unique.add(key)
    if any(str(p) in unique for n in unique for p in PurePosixPath(n).parents):
        raise ValueError("Файл и папка имеют одно имя.")


class ReferencePathError(ValueError):
    """Report a location only, never echo a private draft into MCP diagnostics."""


def dependencies(text, names, descriptor=None):
    """Check declared dependencies and concrete local references, not arbitrary prose."""
    validate_paths(names)
    required = set()
    for pattern in (_MENTION, _LINK):
        for match in pattern.finditer(text):
            value = match[1]
            try:
                filename(value)
            except ValueError:
                line = text.count("\n", 0, match.start(1)) + 1
                raise ReferencePathError(
                    f"SKILL.md, строка {line}. Ссылка похожа на недопустимое имя файла. "
                    "Для встроенного материала укажите номер раздела. Для отдельного файла "
                    "укажите точный путь без шаблонных скобок и приложите файл в ZIP."
                ) from None
            required.add(value)
    if descriptor is not None:
        try:
            meta = json.loads(descriptor)
        except (ValueError, RecursionError, TypeError):
            raise ValueError("Проверьте JSON в skill-package.json.") from None
        if not isinstance(meta, dict) or set(meta) != {"required_files"}:
            raise ValueError("В skill-package.json нужен список required_files.")
        paths = meta["required_files"]
        if not isinstance(paths, list) or len(paths) > MAX_FILES or not all(isinstance(p, str) for p in paths):
            raise ValueError("Проверьте список required_files.")
        required.update(paths)
    for path in required:
        filename(path)
    return sorted(required.difference(names))


def validate_files(files):
    def as_text(path):
        value = files[path]
        return value if isinstance(value, str) else value.decode("utf-8")
    validate_paths(files)
    missing = dependencies(as_text("SKILL.md"), files, as_text(DESCRIPTOR) if DESCRIPTOR in files else None)
    if missing:
        raise ValueError("В пакете не хватает файлов: " + ", ".join(missing[:5]) +
                         ". Добавьте их в ZIP или исправьте ссылки в инструкции.")


def pin(row):
    # The approval is for this exact id, version and every member's digest and length.
    entries = row["files"]
    validate_paths(entries)
    inventory = {key: [spec["sha256"], spec["bytes"]] for key, spec in entries.items()}
    material = [row["name"], row["version"], inventory]
    return hashlib.sha256(json.dumps(material, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def allowed(policy, row):
    expected = policy.get("packages", {}).get(row["name"])
    return bool(expected and row.get("files") and pin(row) == expected)


def needs(row):
    files = row.get("files", {})
    if row["name"] == "datasheet-ru-localizer":
        return ["Исходный документ с характеристиками", "Фото прибора для обложки",
                "Схемы и подписи из исходника, если они есть", "Для PDF нужны Python, Playwright и Chromium"]
    if "assets/render_pdf.py" in files:
        return ["Материалы для документа", "Для PDF нужны Python, Playwright и Chromium"]
    if any(p.startswith(("assets/", "scripts/", "references/")) for p in files):
        return ["Дополнительные файлы из пакета навыка"]
    return []


# Only this reviewed public snapshot is a fallback. Never infer mirrors for other
# skills, uploads, private mounts, new versions or a changed inventory.
_PUBLIC_DATASHEET_PIN = "72cd36f914299bce50ae39ca38874261f3ac72d0e55282a9dd8a4e9e806464be"
_PUBLIC_DATASHEET_BASE = (
    "https://raw.githubusercontent.com/Coffeecan-Oleg/ai-native/"
    "e98f89e94a4dc5168b648328b80aad6b67f5a10a/"
    "gateway/gateway_mcp/corporate_skills/datasheet-ru-localizer/"
)


def _public_files(row):
    """Metadata only. The Gateway never fetches a remote file or issues a bearer URL."""
    if (row["name"] != "datasheet-ru-localizer" or row["version"] != "0.2.0"
            or pin(row) != _PUBLIC_DATASHEET_PIN):
        return None
    return {
        "base_url": _PUBLIC_DATASHEET_BASE,
        "manifest": DESCRIPTOR,
        "manifest_sha256": row["files"][DESCRIPTOR]["sha256"],
        "inventory_sha256": _PUBLIC_DATASHEET_PIN,
        "how": (
            "Если среда разрешает внешнее чтение, получи публичные файлы в Python. Только HTTPS GET "
            "с base_url, без перенаправлений, ключей, cookies и отправки документов. "
            "Сначала проверь SHA-256 manifest, затем получи 29 файлов из required_files. "
            "Учитывай и сам manifest. Проверь все 30 файлов до записи или запуска. "
            "Для каждого относительного имени inventory[name]=[sha256_в_hex,размер_в_байтах]. "
            "Сверь inventory_sha256 с SHA-256 от json.dumps([id,version,inventory], "
            "sort_keys=True,separators=(',',':')).encode('utf-8'). "
            "При несовпадении остановись. Сохрани в новой локальной папке с подкаталогами. "
            "При запрете сети используй ZIP из карточки Платформы."
        ),
    }


def preflight(policy, row, text):
    files = row.get("files", {})
    missing = sorted((set(_MENTION.findall(text)) | set(_LINK.findall(text))).difference(files))
    ready = False
    invalid = False
    try:
        if not missing and allowed(policy, row):
            # Check the real immutable members, not just references parsed from prose.
            if row["name"].startswith("shared-"):
                from gateway_mcp.services import company_library
                current = next(company_library._rows(policy, row["name"], package=True), None)
                if not current or not allowed(policy, current):
                    raise PermissionError
                archive(current)
            else:
                archive(row)
            ready = True
    except (OSError, KeyError, ValueError, TypeError):
        invalid = True
    details = {"tool": "company_skill_package" if ready else None,
            "version": row["version"], "file_count": len(files), "needs": needs(row),
            "missing_count": len(missing), "status": ("incomplete" if missing or invalid else
                                                    "approved" if ready else "manual"),
            "next_step": ("Комплект не прошёл проверку. Сообщи владельцу навыка и остановись." if missing or invalid else
                          "Получи ZIP инструментом company_skill_package, проверь SHA-256 и уточни недостающие исходные данные."
                          if ready else "Если нужны вложения, скачай ZIP из карточки Платформы с личным доступом."),
            "safety": "Не передавай исходные документы шлюзу. Не запускай непроверенные скрипты."}

    if ready and (direct := _public_files(row)):
        next_step = (
            "Если клиент умеет сохранять ответы MCP прямо на диск, используй company_skill_package. "
            "Если доступен только текст в чате, не собирай base64 через модель. Используй direct_files "
            "для проверенной публичной копии либо проверенный локальный ZIP. "
            "Не отправляй исходник. Сначала проверь файлы и возможность собрать PDF."
        )
        details.pop("next_step")
        return {"next_step": next_step, "direct_files": direct, **details}
    return details


def _published_bytes(actor, row):
    """Single published snapshot. No candidates, older versions, or alternate paths."""
    from gateway_mcp.services import skill_lifecycle
    skill_library.authorize(actor)
    with skill_library._db() as conn, conn.cursor() as cur:
        skill_lifecycle.readable(cur, row["name"])
        cur.execute("""select f.path, f.content from platforma_shared_skill_files f
            join platforma_shared_skills s on s.skill_id=f.skill_id
            where s.origin='uploaded' and s.skill_id=%s and s.version=%s""", (row["name"], row["version"]))
        return {r["path"]: bytes(r["content"]) for r in cur.fetchall()}


def _bundled_bytes(row):
    root = corporate_skills.ROOT
    base = root / row["name"]
    if base.is_symlink() or base.resolve().parent != root.resolve():
        raise PermissionError
    blobs = {}
    for name, spec in row["files"].items():
        target = base
        for part in filename(name).parts:
            target = target / part
            if target.is_symlink():
                raise PermissionError
        if not target.resolve().is_relative_to(base.resolve()) or not stat.S_ISREG(target.stat().st_mode):
            raise PermissionError
        with target.open("rb") as stream:
            blobs[name] = stream.read(spec["bytes"] + 1)
    return blobs


def archive(row, *, actor=None):
    identifier = row["name"]
    if not ID.fullmatch(identifier) or row.get("publication_state", "published") != "published":
        raise PermissionError
    filename(identifier)
    entries = row["files"]
    validate_paths(entries)
    total = 0
    for spec in entries.values():
        size = spec["bytes"]
        if type(size) is not int or not 0 < size <= 1024 * 1024 or not HASH.fullmatch(spec["sha256"]):
            raise ValueError("Неверная опись.")
        total += size
    if total > MAX_BYTES:
        raise ValueError("Превышен размер пакета.")
    if identifier.startswith("shared-"):
        if actor is None:
            blobs = {k: v.encode("utf-8") for k, v in row["published_files"].items()}
        else:
            if row.get("reviewed") is not True:
                raise PermissionError
            blobs = _published_bytes(actor, row)
    else:
        blobs = _bundled_bytes(row)
    if set(blobs) != set(entries):
        raise ValueError("Состав изменился.")
    for name, blob in blobs.items():
        spec = entries[name]
        if len(blob) != spec["bytes"] or hashlib.sha256(blob).hexdigest() != spec["sha256"]:
            raise ValueError("Контрольная сумма файла не совпала.")
    validate_files(blobs)
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w") as z:
        for name in sorted(blobs):
            entry = zipfile.ZipInfo(identifier + "/" + name, (2026, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o600) << 16
            z.writestr(entry, blobs[name], compress_type=zipfile.ZIP_DEFLATED)
    return result.getvalue()


def chunk(policy, skill, version, offset=0, sha256="", bulk=False):
    from gateway_mcp.services import company_library
    if not isinstance(skill, str) or not ID.fullmatch(skill) or skill not in policy.get("packages", {}):
        raise PermissionError
    size = 256 * 1024 if bulk else CHUNK
    if type(offset) is not int or offset < 0 or offset % size or (offset and not HASH.fullmatch(sha256)):
        raise ValueError("Invalid cursor")
    row = next(company_library._rows(policy, skill, package=True), None)
    if not row or not allowed(policy, row) or row["version"] != version:
        raise PermissionError
    data = archive(row)
    digest = hashlib.sha256(data).hexdigest()
    if (sha256 and sha256 != digest) or offset >= len(data):
        raise ValueError("Changed package")
    part = data[offset:offset+size]
    end = offset + len(part)
    return {"skill": skill, "version": version, "filename": skill+".zip",
            "encoding":"base64", "total_bytes":len(data), "sha256":digest, "offset":offset,
            "next_offset": end if end < len(data) else None,
            "content":base64.b64encode(part).decode("ascii")}
