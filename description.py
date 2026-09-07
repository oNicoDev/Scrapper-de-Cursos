from playwright.sync_api import Page

import config

_WALK_JS = """
(root) => {
    function inlineToMd(node) {
        let out = '';
        node.childNodes.forEach(child => {
            if (child.nodeType === Node.TEXT_NODE) {
                out += child.textContent;
            } else if (child.nodeType === Node.ELEMENT_NODE) {
                const tag = child.tagName.toLowerCase();
                if (tag === 'a') {
                    out += `[${child.textContent}](${child.getAttribute('href')})`;
                } else if (tag === 'strong' || tag === 'b') {
                    out += `**${inlineToMd(child)}**`;
                } else if (tag === 'em' || tag === 'i') {
                    out += `_${inlineToMd(child)}_`;
                } else {
                    out += inlineToMd(child);
                }
            }
        });
        return out;
    }
    function walkBlocks(container, depth) {
        let lines = [];
        container.querySelectorAll(':scope > div.bn-block-outer').forEach(outer => {
            const block = outer.querySelector(':scope > div.bn-block');
            if (!block) return;
            const content = block.querySelector(':scope > div.bn-block-content');
            const type = content ? content.getAttribute('data-content-type') : null;
            const inline = content
                ? content.querySelector(':scope > p.bn-inline-content, :scope > h1, :scope > h2, :scope > h3')
                : null;
            const indent = '  '.repeat(depth);
            if (inline) {
                const text = inlineToMd(inline).trim();
                if (text) {
                    if (type === 'bulletListItem') lines.push(`${indent}- ${text}`);
                    else if (type === 'numberedListItem') lines.push(`${indent}1. ${text}`);
                    else if (type === 'heading') lines.push(`${indent}## ${text}`);
                    else lines.push(`${indent}${text}`);
                }
            }
            const group = block.querySelector(':scope > div.bn-block-group');
            if (group) {
                lines = lines.concat(walkBlocks(group, depth + 1));
            }
        });
        return lines;
    }
    const topGroup = root.querySelector(':scope > div.bn-block-group') || root;
    return walkBlocks(topGroup, 0).join('\\n');
}
"""


def extract_description_markdown(page: Page) -> str:
    """Converte o editor BlockNote (bn-editor) da aula em markdown (bullets, negrito, links)."""
    try:
        root = page.locator(config.DESCRIPTION_SELECTOR).first
        if root.count() == 0:
            return ""
        return root.evaluate(_WALK_JS).strip()
    except Exception:
        return ""
