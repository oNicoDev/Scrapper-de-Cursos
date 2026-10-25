"""Extraction for Kiwify's current members area (members.kiwify.com).

The sidebar exposes the complete ordered lesson list. Navigation uses that
list, avoiding player controls that are absent from lessons containing only
text or attachments. The selectors below were checked against a live course.
"""

import logging
import os
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from playwright.sync_api import Page, TimeoutError as PWTimeout

from utils import sanitize_filename

log = logging.getLogger("kiwify")

SIDEBAR = "#lesson__modules__desktop"
TITLE = "#lesson__metadata h3"
DESCRIPTION = "#lesson__tab__content__description"
ATTACHMENTS = 'article:has(> header h4:has-text("Anexos")) button[title="Baixar"]'


def lesson_key(url: str) -> str:
    return urlparse(url).path.rstrip("/")


def wait_for_lesson(page: Page, expected_title: str | None = None) -> None:
    page.wait_for_function(
        """expected => {
            const title = document.querySelector('#lesson__metadata h3')?.innerText.trim();
            return !!title && (!expected || title === expected);
        }""",
        arg=expected_title,
        timeout=20_000,
    )


def extract_course_name(page: Page) -> str | None:
    wait_for_lesson(page)
    lesson_title = page.locator(TITLE).inner_text().strip()
    prefix = lesson_title + " - "
    title = page.title().strip()
    if title.startswith(prefix):
        return title[len(prefix):].strip() or None
    log.warning("Não consegui separar o nome do curso do título da aba: %s", title)
    return None


def course_map(page: Page) -> list[dict]:
    """Ordered lesson records from the desktop sidebar, including closed modules."""
    page.wait_for_selector(SIDEBAR + " button", timeout=20_000)
    raw = page.evaluate(
        """(sidebar) => {
            const root = document.querySelector(sidebar);
            if (!root) return [];
            return Array.from(root.querySelectorAll('button'))
                .map(button => {
                    const list = button.nextElementSibling;
                    if (!list || !list.querySelector('a[href]')) return null;
                    const name = button.innerText.split('\\n')[0].trim();
                    return {name, lessons: Array.from(list.querySelectorAll('a[href]'))
                        .map(a => ({name: a.innerText.trim(), href: a.getAttribute('href')}))};
                }).filter(Boolean);
        }""",
        SIDEBAR,
    )
    club = parse_qs(urlparse(page.url).query).get("club", [None])[0]
    entries = []
    for module_index, module in enumerate(raw, 1):
        for lesson_index, lesson in enumerate(module["lessons"], 1):
            if not lesson["name"] or not lesson["href"]:
                continue
            url = urljoin(page.url, lesson["href"])
            parsed = urlparse(url)
            if club and "club" not in parse_qs(parsed.query):
                url = urlunparse(parsed._replace(query=urlencode({"club": club})))
            entries.append({
                "key": lesson_key(url),
                "url": url,
                "module_name": module["name"],
                "module_number": f"{module_index:02d}",
                "lesson_name": lesson["name"],
                "lesson_number": f"{lesson_index:02d}",
            })
    if not entries:
        raise RuntimeError("A barra lateral da Kiwify não trouxe nenhuma aula; confira o curso aberto.")
    log.info("Kiwify: %d módulo(s), %d aula(s) mapeada(s).", len(raw), len(entries))
    return entries


def has_media(page: Page) -> bool:
    """Detect native or externally embedded video after lesson content loads."""
    # Text-only lessons keep this article in the DOM but hide it. Waiting for
    # visibility would time out and abort the entire course at the first one.
    page.wait_for_selector("#lesson__content", state="attached", timeout=10_000)
    try:
        page.wait_for_selector("#lesson__content video", state="attached", timeout=3_000)
        return True
    except PWTimeout:
        return bool(page.evaluate(
            """() => Array.from(document.querySelectorAll('#lesson__content iframe'))
                .some(f => /youtube|youtu.be|vimeo/i.test(f.src))"""
        ))


def embedded_video_url(page: Page) -> str | None:
    """yt-dlp can handle externally embedded YouTube/Vimeo videos directly."""
    return page.evaluate(
        """() => Array.from(document.querySelectorAll('#lesson__content iframe'))
            .map(f => f.src)
            .find(src => /youtube|youtu.be|vimeo/i.test(src)) || null"""
    )


_HTML_TO_MD = """root => {
    const inline = node => Array.from(node.childNodes).map(child => {
        if (child.nodeType === Node.TEXT_NODE) return child.textContent;
        if (child.nodeType !== Node.ELEMENT_NODE) return '';
        const tag = child.tagName.toLowerCase(), body = inline(child);
        if (tag === 'a') return '[' + (body.trim() || child.href) + '](' + child.href + ')';
        if (tag === 'strong' || tag === 'b') return '**' + body.trim() + '**';
        if (tag === 'em' || tag === 'i') return '_' + body.trim() + '_';
        if (tag === 'br') return '\\n';
        return body;
    }).join('');
    const blocks = [];
    const walk = (node, depth=0) => Array.from(node.children).forEach(child => {
        const tag = child.tagName.toLowerCase();
        if (tag === 'ul' || tag === 'ol') { walk(child, depth + 1); return; }
        if (tag === 'li') {
            const mark = child.parentElement.tagName.toLowerCase() === 'ol' ? '1.' : '-';
            const value = inline(child).trim();
            if (value) blocks.push('  '.repeat(Math.max(depth - 1, 0)) + mark + ' ' + value);
            return;
        }
        if (/^h[1-6]$/.test(tag)) {
            const value = inline(child).trim();
            if (value) blocks.push('## ' + value);
            return;
        }
        if (tag === 'div' || tag === 'article' || tag === 'section') {
            walk(child, depth); return;
        }
        const value = inline(child).trim();
        if (value) blocks.push(value);
    });
    walk(root);
    return blocks.join('\\n\\n').trim();
}"""


def extract_description_markdown(page: Page) -> str:
    root = page.locator(DESCRIPTION).first
    if not root.count():
        return ""
    return (root.evaluate(_HTML_TO_MD) or "").strip()


def download_attachments(page: Page, lesson_dir: str, timeout: int) -> dict:
    result = {"total": 0, "ok": 0, "ja_existe": 0, "falhou": 0}
    buttons = page.locator(ATTACHMENTS)
    result["total"] = buttons.count()
    for index in range(result["total"]):
        button = buttons.nth(index)
        try:
            label = button.locator("span.block.truncate").first.inner_text(timeout=1_000).strip()
        except Exception:
            label = ""
        expected = os.path.join(lesson_dir, sanitize_filename(label)) if label else None
        if expected and os.path.exists(expected):
            result["ja_existe"] += 1
            log.info("Anexo já existe — pulando: %s", expected)
            continue
        try:
            with page.expect_download(timeout=timeout) as pending:
                button.click()
            download = pending.value
            name = sanitize_filename(label if os.path.splitext(label)[1] else download.suggested_filename)
            destination = os.path.join(lesson_dir, name)
            download.save_as(destination)
            result["ok"] += 1
            log.info("Anexo salvo: %s", destination)
        except Exception as exc:
            result["falhou"] += 1
            log.warning("Falha no anexo '%s': %s", label, exc)
    return result


def go_to_next_lesson(page: Page, entries: list[dict]) -> str:
    current = lesson_key(page.url)
    positions = {entry["key"]: index for index, entry in enumerate(entries)}
    index = positions.get(current)
    if index is None:
        log.error("A aula atual não aparece no mapa da Kiwify: %s", current)
        return "erro"
    if index + 1 == len(entries):
        return "fim"
    following = entries[index + 1]
    try:
        page.goto(following["url"], wait_until="domcontentloaded", timeout=20_000)
        wait_for_lesson(page, following["lesson_name"])
        return "ok"
    except PWTimeout:
        log.error("Timeout ao abrir a próxima aula Kiwify: %s", following["lesson_name"])
        return "erro"
    except Exception as exc:
        log.error("Falha ao abrir a próxima aula Kiwify '%s': %s", following["lesson_name"], exc)
        return "erro"
