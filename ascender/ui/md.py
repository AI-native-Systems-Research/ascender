"""A small Markdown to HTML, for an inbox item's full text on the page
(owner, 2026-12-02: "markdown inside a code block is hard to read").

Only what the items and study files use: headings, paragraphs, bullet and
numbered lists, tables, "> " quotes, fenced code blocks, `code`, **bold**,
*italic* and [links](https://...).
Every bit of text is escaped first, so nothing in the file can add a tag,
a script or a style; a link is kept only for http(s) addresses. Anything
else shows as plain text. No outside library: the page works offline.
"""
from __future__ import annotations

import re
from html import escape

_FENCE = re.compile(r"^\s*```")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_NUMBER = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<![\w*])\*(?!\s)([^*]+?)(?<!\s)\*(?![\w*])")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
_ROW = re.compile(r"^\s*\|.*\|\s*$")
_RULE_ROW = re.compile(r"^\s*\|(\s*:?-+:?\s*\|)+\s*$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")


def _cells(line: str) -> list[str]:
    """A table row's cells: the text between the pipes, trimmed. A pipe
    inside `code` still splits (as plain Markdown readers do)."""
    return [c.strip() for c in line.strip()[1:-1].split("|")]


def _table(rows: list[str]) -> str:
    """Rows of "| a | b |" lines as a table. The first row is the head when
    the second is the "|---|---|" line; every row is cut or padded to the
    head's width."""
    head = _cells(rows[0]) if len(rows) > 1 and _RULE_ROW.match(rows[1]) else None
    body = rows[2:] if head else rows
    width = len(head) if head else max(len(_cells(r)) for r in body)

    def fit(cells: list[str]) -> list[str]:
        return (cells + [""] * width)[:width]

    out = ['<div class="md-table"><table>']
    if head:
        out.append("<thead><tr>" + "".join(f"<th>{_inline(c)}</th>" for c in fit(head))
                   + "</tr></thead>")
    out.append("<tbody>" + "".join(
        "<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in fit(_cells(r))) + "</tr>"
        for r in body) + "</tbody></table></div>")
    return "".join(out)


def _inline(text: str) -> str:
    """One line's inline marks, on text escaped first. Code spans are set
    aside so nothing inside them is read as a mark."""
    spans: list[str] = []

    def keep(m: re.Match) -> str:
        spans.append(f"<code>{escape(m.group(1), quote=True)}</code>")
        return f"\x00{len(spans) - 1}\x00"

    out = escape(_CODE.sub(keep, text), quote=True)
    out = _LINK.sub(lambda m: f'<a href="{m.group(2)}" rel="noreferrer">{m.group(1)}</a>', out)
    out = _BOLD.sub(r"<b>\1</b>", out)
    out = _ITALIC.sub(r"<i>\1</i>", out)
    return re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], out)


def to_html(text: str, *, top: int = 3) -> str:
    """`text` as HTML. A "#" heading becomes <h`top`>, "##" the next, and so
    on (at most <h6>), so the item's headings sit under the page's own."""
    out: list[str] = []
    para: list[str] = []
    items: list[str] = []
    list_tag = ""
    lines = str(text or "").splitlines()

    def flush() -> None:
        nonlocal list_tag
        if para:
            out.append("<p>" + " ".join(_inline(l.strip()) for l in para) + "</p>")
            para.clear()
        if items:
            out.append(f"<{list_tag}>" + "".join(f"<li>{x}</li>" for x in items)
                       + f"</{list_tag}>")
            items.clear()
            list_tag = ""

    i = 0
    while i < len(lines):
        line = lines[i]
        if _FENCE.match(line):
            flush()
            body = []
            i += 1
            while i < len(lines) and not _FENCE.match(lines[i]):
                body.append(lines[i])
                i += 1
            out.append(f'<pre class="md-code">{escape(chr(10).join(body), quote=True)}</pre>')
            i += 1
            continue
        if _ROW.match(line):
            flush()
            rows = []
            while i < len(lines) and _ROW.match(lines[i]):
                rows.append(lines[i])
                i += 1
            out.append(_table(rows))
            continue
        if _QUOTE.match(line):
            flush()
            quoted = []
            while i < len(lines) and _QUOTE.match(lines[i]):
                quoted.append(_QUOTE.match(lines[i]).group(1))
                i += 1
            out.append("<blockquote>" + to_html("\n".join(quoted), top=top) + "</blockquote>")
            continue
        h = _HEADING.match(line)
        b = _BULLET.match(line)
        n = None if b else _NUMBER.match(line)
        if not line.strip():
            flush()
        elif h:
            flush()
            level = min(6, top + len(h.group(1)) - 1)
            out.append(f"<h{level}>{_inline(h.group(2))}</h{level}>")
        elif b or n:
            tag = "ul" if b else "ol"
            if para or (items and list_tag != tag):
                flush()
            list_tag = tag
            items.append(_inline((b or n).group(1)))
        elif items and line.startswith(("  ", "\t")):
            items[-1] += " " + _inline(line.strip())     # a list item that goes on
        else:
            if items:
                flush()
            para.append(line)
        i += 1
    flush()
    return "".join(out)
