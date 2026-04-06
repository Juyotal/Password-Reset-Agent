from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Optional

from playwright.async_api import Frame, Page

logger = logging.getLogger(__name__)

FRAME_XPATH_PREFIX = "frame:"

_SIMPLIFY_JS = """
() => {
    const INTERACTIVE = new Set([
        'a', 'button', 'input', 'select', 'textarea', 'option',
        'label', 'form', 'details', 'summary'
    ]);
    const STRUCTURAL = new Set([
        'div', 'section', 'main', 'nav', 'header', 'footer',
        'article', 'aside', 'ul', 'ol', 'li', 'table', 'tr', 'td', 'th',
        'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'span', 'fieldset', 'legend'
    ]);
    const SKIP = new Set([
        'script', 'style', 'noscript', 'svg', 'path', 'meta', 'link', 'br', 'hr'
    ]);
    const KEEP_ATTRS = new Set([
        'id', 'name', 'type', 'value', 'placeholder', 'href', 'role',
        'aria-label', 'aria-labelledby', 'aria-describedby', 'aria-required',
        'for', 'action', 'method', 'title', 'data-testid',
        'disabled', 'readonly', 'required', 'checked', 'selected',
        'maxlength', 'minlength', 'pattern'
    ]);
    const SEMANTIC_ATTRS = ['id', 'role', 'aria-label', 'aria-labelledby', 'data-testid'];
    const MAX_DEPTH = 25;
    const MAX_TEXT = 200;

    let interactiveCount = 0;
    const iframesFound = [];

    function isVisible(el) {
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden') {
            return false;
        }
        return true;
    }

    function hasMeaningfulAttrs(el) {
        return SEMANTIC_ATTRS.some(a => el.hasAttribute(a));
    }

    function getChildXPath(parentXPath, childNode, siblings) {
        if (childNode.nodeType !== Node.ELEMENT_NODE) return parentXPath;
        const childTag = childNode.tagName.toLowerCase();
        let sameTagIndex = 1;
        let sameTagCount = 0;
        for (let j = 0; j < siblings.length; j++) {
            if (siblings[j].nodeType === Node.ELEMENT_NODE &&
                siblings[j].tagName.toLowerCase() === childTag) {
                sameTagCount++;
                if (siblings[j] === childNode) sameTagIndex = sameTagCount;
            }
        }
        return sameTagCount > 1
            ? parentXPath + '/' + childTag + '[' + sameTagIndex + ']'
            : parentXPath + '/' + childTag;
    }

    function processNode(node, depth, xpath) {
        if (depth > MAX_DEPTH) return '';

        if (node.nodeType === Node.TEXT_NODE) {
            const text = node.textContent.trim();
            if (!text) return '';
            return text.length > MAX_TEXT ? text.substring(0, MAX_TEXT) + '...' : text;
        }
        if (node.nodeType !== Node.ELEMENT_NODE) return '';

        const tag = node.tagName.toLowerCase();
        if (SKIP.has(tag)) return '';

        if (tag === 'img') {
            const alt = node.getAttribute('alt');
            return alt ? '[image: ' + alt + ']' : '';
        }

        // Emit a placeholder for iframes so Python can inline their content
        if (tag === 'iframe') {
            const name = node.getAttribute('name') || node.getAttribute('id') || '';
            const src = node.getAttribute('src') || '';
            if (name) {
                iframesFound.push({ name: name, src: src });
                return '<iframe name="' + name + '" src="' + src + '">__IFRAME:' + name + '__</iframe>';
            }
            return '';
        }

        const isInteractive = INTERACTIVE.has(tag);
        const isStructural = STRUCTURAL.has(tag);

        if (!isInteractive && !isVisible(node)) return '';

        const children = node.childNodes;
        let childResults = [];
        for (let i = 0; i < children.length; i++) {
            const childXPath = getChildXPath(xpath, children[i], children);
            const result = processNode(children[i], depth + 1, childXPath);
            if (result) childResults.push(result);
        }

        const childContent = childResults.join('');

        if (!isInteractive && !isStructural) {
            return childContent;
        }

        if (!isInteractive && !childContent.trim()) {
            return '';
        }

        if (!isInteractive && isStructural && !hasMeaningfulAttrs(node)) {
            return childContent;
        }

        let attrs = '';
        if (isInteractive) {
            interactiveCount++;
            let attrParts = ['xpath="' + xpath + '"'];
            for (const attr of node.attributes) {
                if (KEEP_ATTRS.has(attr.name)) {
                    let val = attr.value;
                    if (attr.name === 'class') {
                        val = val.split(/\\s+/).slice(0, 3).join(' ');
                    }
                    if (val.length > 80) val = val.substring(0, 80) + '...';
                    attrParts.push(attr.name + '="' + val + '"');
                }
            }
            attrs = ' ' + attrParts.join(' ');
        } else {
            let attrParts = [];
            for (const attrName of SEMANTIC_ATTRS) {
                if (node.hasAttribute(attrName)) {
                    attrParts.push(attrName + '="' + node.getAttribute(attrName) + '"');
                }
            }
            if (node.hasAttribute('aria-required')) {
                attrParts.push('aria-required="' + node.getAttribute('aria-required') + '"');
            }
            if (attrParts.length) attrs = ' ' + attrParts.join(' ');
        }

        return '<' + tag + attrs + '>' + childContent + '</' + tag + '>';
    }

    const result = processNode(document.body, 0, '/html/body');
    return JSON.stringify({
        html: result,
        interactiveCount: interactiveCount,
        iframes: iframesFound
    });
}
"""


@dataclass
class DOMSnapshot:
    simplified_html: str
    url: str
    title: str
    interactive_element_count: int


class DOMExtractor:
    """Extracts and simplifies page DOM for LLM consumption.

    Strips out scripts, styles, SVGs, and non-essential attributes to produce
    a compact but navigable representation that preserves interactive elements,
    their hierarchy, and visible text content.

    Bare wrapper elements (structural tags with no semantic attributes) are
    collapsed so they don't consume depth budget — this prevents MUI / React
    style deep-nesting from hiding interactive controls.

    Iframes are detected and their content is extracted via Playwright's frame
    API, then inlined into the parent DOM.  XPaths inside an iframe are prefixed
    with ``frame:<name>:`` so the action executor can route to the right frame.
    """

    def __init__(self, max_depth: int = 25, max_text_length: int = 200):
        self.max_depth = max_depth
        self.max_text_length = max_text_length

    async def extract(self, page: Page, retries: int = 3) -> DOMSnapshot:
        for attempt in range(retries):
            try:
                return await self._do_extract(page)
            except Exception as e:
                if "Execution context was destroyed" in str(e) and attempt < retries - 1:
                    import asyncio
                    wait = 2 * (attempt + 1)
                    logger.warning(
                        f"Page still navigating, retrying in {wait}s "
                        f"(attempt {attempt + 1}/{retries})"
                    )
                    await asyncio.sleep(wait)
                    continue
                raise

    async def _do_extract(self, page: Page) -> DOMSnapshot:
        await page.wait_for_load_state("domcontentloaded")

        url = page.url
        title = await page.title()

        raw = await page.evaluate(_SIMPLIFY_JS)
        parsed = json.loads(raw)

        html = parsed["html"]
        interactive_count = parsed["interactiveCount"]
        iframes_found: list[dict] = parsed.get("iframes", [])

        for iframe_info in iframes_found:
            frame_name = iframe_info["name"]
            placeholder = f"__IFRAME:{frame_name}__"
            if placeholder not in html:
                continue

            frame = self._find_frame(page, frame_name)
            if not frame:
                logger.warning(f"Frame '{frame_name}' not found in page")
                html = html.replace(placeholder, "[iframe content unavailable]")
                continue

            try:
                frame_raw = await frame.evaluate(_SIMPLIFY_JS)
                frame_parsed = json.loads(frame_raw)
                frame_html = frame_parsed["html"]
                frame_html = frame_html.replace(
                    'xpath="', f'xpath="{FRAME_XPATH_PREFIX}{frame_name}:'
                )
                html = html.replace(placeholder, frame_html)
                interactive_count += frame_parsed["interactiveCount"]
                logger.info(
                    f"Inlined iframe '{frame_name}': "
                    f"{frame_parsed['interactiveCount']} interactive elements"
                )
            except Exception as e:
                logger.warning(f"Failed to extract iframe '{frame_name}': {e}")
                html = html.replace(placeholder, "[iframe content unavailable]")

        formatted = self._format_html(html)

        snapshot = DOMSnapshot(
            simplified_html=formatted,
            url=url,
            title=title,
            interactive_element_count=interactive_count,
        )

        logger.info(
            f"DOM extracted: {len(formatted)} chars, "
            f"{snapshot.interactive_element_count} interactive elements"
        )
        return snapshot

    @staticmethod
    def _find_frame(page: Page, name: str) -> Optional[Frame]:
        """Find a child frame by name, falling back to matching by id in the URL."""
        frame = page.frame(name=name)
        if frame:
            return frame
        for f in page.frames:
            if f.name == name or f.url.endswith(f"#{name}"):
                return f
        return None

    def _format_html(self, html: str) -> str:
        """Add basic indentation for readability."""
        indent = 0
        result = []
        tokens = re.split(r"(<[^>]+>)", html)
        for token in tokens:
            if not token.strip():
                continue
            if token.startswith("</"):
                indent = max(0, indent - 1)
                result.append("  " * indent + token)
            elif token.startswith("<") and not token.endswith("/>"):
                result.append("  " * indent + token)
                if not token.startswith("<input") and not token.startswith("<br"):
                    indent += 1
            else:
                text = token.strip()
                if text:
                    result.append("  " * indent + text)
        return "\n".join(result)
