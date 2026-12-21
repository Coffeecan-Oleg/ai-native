"""Local build for a trusted host with an existing company MCP session.

This is an opt-in adapter. Only the operator's reviewed inventory is executable.
The adapter keeps both the source data and the ZIP outside the model conversation.
"""
import asyncio
import os
from pathlib import Path
import tempfile

from client import receive

# Replace only after local code review. Do not fetch this value from an MCP response.
REVIEWED = "72cd36f914299bce50ae39ca38874261f3ac72d0e55282a9dd8a4e9e806464be"


async def build(session, *, content, photo, output, python, browser):
    """content is the agent's local JSON layout, after translation and figure extraction."""
    content, photo, output, python, browser = map(
        lambda p: Path(p).resolve(), (content, photo, output, python, browser))
    missing = [title for title, path in (("данные документа",content), ("фото прибора",photo),
               ("Python",python), ("Chromium",browser)) if not path.is_file()]
    if missing:
        raise ValueError("Для сборки нужны " + ", ".join(missing) + ".")
    if content.suffix.lower() != ".json" or output.suffix.lower() != ".pdf":
        raise ValueError("Нужны локальная разметка JSON и выходной файл PDF.")
    if not output.parent.is_dir() or output.exists():
        raise ValueError("Укажите новое имя PDF в существующей папке.")
    with tempfile.TemporaryDirectory(prefix="akm-ds-") as scratch:
        skill, _, receipt = await receive(session,"datasheet-ru-localizer", scratch, approval=REVIEWED)
        script = skill / "assets" / "render_pdf.py"
        pdf = Path(scratch) / "checked.pdf"
        env = {k:v for k,v in os.environ.items() if k.upper() in {
            "PATH","SYSTEMROOT","WINDIR","LANG","HOME","TMP","TEMP","TMPDIR",
            "USERPROFILE","LOCALAPPDATA","APPDATA","PROGRAMFILES","PROGRAMFILES(X86)"}}
        env["AKMETRON_CHROMIUM"] = str(browser)
        proc = await asyncio.create_subprocess_exec(
            str(python),"-I","-B","-X","utf8",str(script),str(content),str(pdf),str(photo),
            cwd=scratch,env=env,stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(),timeout=90)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode or not pdf.is_file():
            raise ValueError(stderr.decode("utf-8","replace")[:650] or "Сборка не завершена.")
        data = pdf.read_bytes()
        if not data.startswith(b"%PDF-"):
            raise ValueError("Проверьте результат сборки.")
        with output.open("xb") as target:
            target.write(data)
        return receipt, stdout.decode("utf-8","replace").strip()
