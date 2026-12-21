#!/usr/bin/env python3
"""python render_pdf.py content.json output.pdf device_photo [--check]
Legacy JS requires --trusted-js. Never use that switch with customer files.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ASSETS = Path(__file__).resolve().parent
LIMIT = 12 * 1024 * 1024


def uri(path, mime=None):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > LIMIT:
        raise ValueError(f"Проверьте файл {path.name} и размер до 12 МиБ.")
    raw = path.read_bytes()
    if not mime:
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
            mime = "image/webp"
        else:
            raise ValueError(f"Нужно изображение PNG, JPEG или WebP ({path.name}).")
    return "data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii")


def media_file(root, name):
    parts = name.split("/")
    if any(not p or p.startswith(".") or p.endswith((" ", ".")) or
           any(ord(c) < 32 or c in '\\:*?"<>|' for c in p) for p in parts):
        raise ValueError("Для иллюстрации нужен локальный путь внутри папки документа.")
    cur = root
    for part in parts:
        cur = cur / part
        if cur.is_symlink() or not cur.resolve().is_relative_to(root):
            raise ValueError("Ссылки на внешние файлы недопустимы.")
    return cur


def load_content(path, trusted):
    text = path.read_text(encoding="utf-8-sig")
    if len(text) > 2_000_000:
        raise ValueError("Слишком большой файл разметки.")
    if trusted and path.suffix.lower() == ".js":
        return text, {}, None
    if text.strip().startswith("window.DATASHEET"):
        text = text.partition("=")[2].strip().removesuffix(";")
    obj = json.loads(text)
    if not isinstance(obj.get("brand"), dict) or not obj.get("pages") or obj["pages"][0]["type"] != "cover":
        raise ValueError("Нужны brand и обложка первым листом.")
    figures, captions, errors = {}, [], []
    total = 0
    for idx, sheet in enumerate(obj["pages"]):
        if idx == 0:
            if len(sheet["highlights"]) != 3 or sheet.get("blocks"):
                raise ValueError("На обложке нужны три коротких показателя. Рисунки разместите в разделах.")
            continue
        if sheet["type"] != "spec" or not sheet.get("blocks"):
            raise ValueError("Заполните раздел и его блоки.")
        for block in sheet["blocks"]:
            if "figure" not in block:
                if not set(block).intersection({"group", "h2", "rows", "matrix", "list", "note"}):
                    raise ValueError("Неизвестный тип блока.")
                continue
            fig = block["figure"]
            name, caption = fig.get("src"), fig.get("caption")
            if len(block) != 1 or not all(isinstance(s, str) and s.strip() for s in (name, caption)):
                raise ValueError("Каждому рисунку нужны отдельный блок, путь и подпись.")
            captions.append(caption)
            if len(captions) > 100:
                raise ValueError("Допустимо до 100 рисунков.")
            try:
                image = media_file(path.resolve().parent, name)
                total += image.stat().st_size
                if total > 64 * 1024 * 1024:
                    raise ValueError("Рисунки занимают более 64 МиБ.")
                if name not in figures:
                    figures[name] = uri(image)
            except (OSError, ValueError) as exc:
                errors.append(f"Рисунок {len(captions)} ({name}) — {exc}")
    if errors:
        raise ValueError("\n".join(errors))
    # No customer JS or HTML. JSON.parse also keeps __proto__ an ordinary key.
    literal = json.dumps(json.dumps(obj, allow_nan=False)).replace("<", "\\u003c")
    return "window.__AKM_TEXT__=true;window.DATASHEET=JSON.parse(" + literal + ");", figures, captions


def build(content, photo, trusted):
    code, figures, captions = load_content(content, trusted)
    css = (ASSETS / "datasheet.css").read_text(encoding="utf-8")
    def inline(match):
        name = match[1].removeprefix("assets/")
        if not re.fullmatch(r"fonts/[\w-]+\.woff2|puzzle-pattern\.svg", name):
            raise ValueError("Проверьте ресурсы фирменного стиля.")
        mime = "font/woff2" if name.endswith("woff2") else "image/svg+xml"
        return 'url("' + uri(ASSETS / name, mime) + '")'
    css = re.sub(r'url\("([^"]+)"\)', inline, css)
    renderer = (ASSETS / "renderer.js").read_text(encoding="utf-8")
    embed = json.dumps(figures).replace("<", "\\u003c")
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:">
<style>{css}</style></head><body class="ds-doc"><div id="ds-stack" class="ds-stack"></div>
<script>window.__AKM_PHOTO__='{uri(photo)}';window.__AKM_LOGO__='{uri(ASSETS/'logo-mark.png')}';
window.__AKM_FIGURES__=JSON.parse({embed!r});</script>
<script>{code}</script><script>{renderer}</script></body></html>""", captions


def run(args):
    errors = []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        errors.append("В среде сборки отсутствует Playwright.")
    for label, item in (("Исходные данные", args.content), ("Фото прибора", args.photo)):
        if not item.is_file():
            errors.append(f"{label} — отсутствует {item.name}.")
    manifest = ASSETS.parent / "skill-package.json"
    if not manifest.is_file():
        errors.append("Нет описи skill-package.json.")
    else:
        for name in json.loads(manifest.read_text(encoding="utf-8"))["required_files"]:
            if not media_file(ASSETS.parent, name).is_file():
                errors.append("В комплекте отсутствует " + name)
    if errors:
        raise ValueError("\n".join(errors))
    html, captions = build(args.content, args.photo, args.trusted_js)
    with sync_playwright() as pw:
        browser_path = os.environ.get("AKMETRON_CHROMIUM") or pw.chromium.executable_path
        if not Path(browser_path).is_file():
            raise ValueError("Нужен Chromium. Укажите AKMETRON_CHROMIUM.")
        browser = pw.chromium.launch(executable_path=browser_path)
        page = browser.new_page(offline=True, viewport={"width": 794, "height": 1123})
        page.route("**/*", lambda route: route.abort())
        page.emulate_media(media="print")
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.set_content(html, wait_until="load")
        page.wait_for_function("window.__AKM_READY__ || window.__AKM_ERROR__", timeout=15000)
        if errors or page.evaluate("window.__AKM_ERROR__"):
            raise ValueError("Проверьте данные для вёрстки. " + str(page.evaluate("window.__AKM_ERROR__")))
        measured = page.evaluate("""async () => {
            await document.fonts.ready;
            await Promise.all([...document.images].map(img => img.decode()));
            const pages = [...document.querySelectorAll('.ds-page')];
            const failed = [...document.fonts].some(f => f.status==='error');
            return {pages: pages.length, failed, captions:[...document.querySelectorAll('figcaption')].map(e=>e.textContent),
                overflow:pages.some(p => {
                    const limit=Math.min(p.querySelector('.ds-foot')?.getBoundingClientRect().top ?? Infinity,
                                         p.getBoundingClientRect().top + 1100);
                    const body=p.querySelector('.ds-body');
                    return p.getBoundingClientRect().height > 1124 || body.scrollWidth > body.clientWidth+1 ||
                        [...body.children].some(el => el.getBoundingClientRect().bottom > limit+1);
                })};
        }""")
        if not measured["pages"] or measured["failed"] or measured["overflow"]:
            raise ValueError("Проверьте шрифты и размеры блоков. Вёрстка выходит за границы листа.")
        if captions is not None and captions != measured["captions"]:
            raise ValueError("Нарушена последовательность рисунков.")
        if not args.check:
            data = page.pdf(format="A4", print_background=True, margin=dict.fromkeys(["top","bottom","left","right"], "0"))
            if args.output.suffix.lower() != ".pdf" or args.output.resolve() in (args.content.resolve(), args.photo.resolve()):
                raise ValueError("Укажите отдельный выходной PDF.")
            with tempfile.NamedTemporaryFile(dir=args.output.parent, delete=False) as tmp:
                tmp.write(data)
            try:
                os.replace(tmp.name, args.output)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        browser.close()
        print(f"OK A4 — листов {measured['pages']}, рисунков {len(measured['captions'])}.",
              "Проверка без сохранения." if args.check else args.output.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("content", "output", "photo"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--trusted-js", action="store_true")
    try:
        run(parser.parse_args())
    except Exception as error:
        print("Сборка остановлена. " + str(error)[:650], file=sys.stderr)
        sys.exit(2)
