"""Adapter for an already authenticated MCP session. No keys, shell or code execution."""
import base64
import hashlib
import io
import json
from pathlib import Path
import re
import stat
import tempfile
import unicodedata
import zipfile

MAX = 8 * 1024 * 1024
HASH = re.compile("[0-9a-f]{64}")
RESERVED = re.compile(r"(?i)(aux|prn|con|nul|com[1-9]|lpt[1-9])(\..*)?")


def require(ok):
    if not ok:
        raise ValueError("Комплект не прошёл проверку. Не запускайте программу сборки.")


def checked_files(blob, skill, version, approval):
    """Check all bytes against a trusted inventory pin before writing any member."""
    require(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", skill) and not RESERVED.fullmatch(skill))
    blobs, seen = {}, set()
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        rows = archive.infolist()
        require(0 < len(rows) <= 64 and sum(row.file_size for row in rows) <= MAX)
        for row in rows:
            require(stat.S_ISREG(row.external_attr >> 16) and row.file_size <= 1024 * 1024)
            require(row.filename == row.orig_filename and row.filename.startswith(skill + "/"))
            name = row.filename[len(skill)+1:]
            key = unicodedata.normalize("NFC", name).casefold()
            require(key not in seen and len(name) <= 240)
            for part in name.split("/"):
                require(part and not part.startswith(".") and not RESERVED.fullmatch(part)
                        and not part.endswith((" ", "."))
                        and not any(unicodedata.category(c).startswith("C") or c in '\\:<>|*?"' for c in part))
            seen.add(key)
            blobs[name] = archive.read(row)
    require("SKILL.md" in blobs)
    for name in seen:
        parts = name.split("/")
        require(all("/".join(parts[:i]) not in seen for i in range(1,len(parts))))
    inventory = {name:[hashlib.sha256(data).hexdigest(),len(data)] for name,data in blobs.items()}
    material = json.dumps([skill,version,inventory], sort_keys=True, separators=(",",":"))
    require(hashlib.sha256(material.encode()).hexdigest() == approval)
    return blobs


async def receive(session, skill, destination, *, approval):
    """Return a local directory, verified ZIP bytes and a receipt. Use a private workspace."""
    async def call(name, **args):
        reply = await session.call_tool(name,args)
        if reply.isError:
            raise PermissionError("Не удалось прочитать пакет. Проверьте доступ и актуальную версию.")
        return json.loads(reply.content[0].text)

    require(HASH.fullmatch(approval))
    info = await call("company_skill_read",skill=skill)
    meta = info.get("package") or {}
    if info["id"] != skill or meta.get("tool") != "company_skill_package":
        raise PermissionError(meta.get("next_step", "Вложения недоступны."))
    version = info["version"]
    packet = bytearray()
    sha, total = "", None
    ids = []
    for _ in range(34):
        part = await call("company_skill_package", skill=skill, version=version, offset=len(packet), sha256=sha, bulk=True)
        require(part["skill"] == skill and part["version"] == version and part["offset"] == len(packet)
                and part["encoding"] == "base64" and 0 < len(part["content"]) <= 350000)
        if not packet:
            sha, total = part["sha256"], part["total_bytes"]
            require(HASH.fullmatch(sha) and 0 < total <= MAX + 65536)
        require(part["sha256"] == sha and part["total_bytes"] == total)
        packet.extend(base64.b64decode(part["content"],validate=True))
        ids.append(part["gateway_request_id"])
        require(len(packet) <= total)
        if part["next_offset"] is None:
            break
        require(part["next_offset"] == len(packet) < total)
    else:
        raise ValueError("Слишком много частей архива.")
    require(len(packet) == total and hashlib.sha256(packet).hexdigest() == sha)
    files = checked_files(packet, skill, version, approval)
    require(len(files) == meta["file_count"])
    root = Path(tempfile.mkdtemp(prefix="mcp-",dir=destination))/skill
    root.mkdir(mode=0o700)
    for name, data in files.items():
        dest = root/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        with dest.open("xb") as target:
            target.write(data)
    return root, bytes(packet), dict(skill=skill,version=version,sha256=sha,bytes=total,
                                    files=len(files),parts=len(ids),needs=meta["needs"],request_ids=ids)
