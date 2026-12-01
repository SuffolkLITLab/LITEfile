"""Email-safe progress graphics for the proxy's HTML-capable SendGrid transport."""

import re
from html import escape
from string import Template
from urllib.parse import urlsplit

from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from markdown_it import MarkdownIt

from efile.services.filings import filing_tracker
from efile.utils.ui_text import LINK_PROTOCOLS


def _progress(status, timing):
    return render_to_string(
        "efile/emails/filing_progress.html", {"tracker": filing_tracker(status, timing=timing)}
    ).strip()


def _neutral_progress(timing):
    # The callback provides a display label, not reliably a raw status code.
    # Only show progress for explicit known values; do not guess unknown stages.
    choices = {
        "submitting": ("submitting", "in progress"),
        "submitted": ("submitted", "received by the e-filing system"),
        "receipted": ("receipted", "received by the court"),
        "under-review": ("under-review", "under review"),
        "reviewed": ("reviewed",),
        "returned": ("returned", "returned for changes", "returned to filer"),
    }
    parts = []
    for index, (status, labels) in enumerate(choices.items()):
        condition = " or ".join(f'status|lower == "{label}"' for label in labels)
        parts.append("{% " + ("if" if index == 0 else "elif") + " " + condition + " %}")
        parts.append(_progress(status, timing))
    parts.append("{% endif %}")
    return "".join(parts)


_LINK_STYLE = "color:#003c71;text-decoration:underline;"
_TRACKER_LINK_TARGETS = {"$tracker_url", "$%7Btracker_url%7D"}


class EmailMarkdown(MarkdownIt):
    def validateLink(self, url):
        # Configured links need an email-safe destination. A tracker link can
        # also use an author-supplied Markdown label.
        if url in _TRACKER_LINK_TARGETS:
            return True
        try:
            parts = urlsplit(url)
            destination = parts.hostname if parts.scheme in {"http", "https"} else parts.path
        except ValueError:
            return False
        return bool(destination) and parts.scheme in LINK_PROTOCOLS and super().validateLink(url)


def _delivery_condition(state, start, end, silent):
    """Keep a standalone proxy condition outside the paragraph or list it controls."""
    line = state.src[state.bMarks[start] + state.tShift[start] : state.eMarks[start]].rstrip()
    if line.count("%}") != 1 or not re.fullmatch(r"{%\s*(?:if|elif|else|endif)\b.*%}", line):
        return False
    if not silent:
        token = state.push("html_block", "", 0)
        # This standalone directive is repository-owned proxy code. Jinjava
        # consumes it before delivery and needs its literal comparison operators.
        token.content = line + "\n"
        state.line = start + 1
    return True


def _markdown_body(template, values):
    tracker_url = values["tracker_url"]
    parser = EmailMarkdown("commonmark", {"html": False, "breaks": True}).disable(["image", "text_join"])

    parser.block.ruler.before("paragraph", "delivery_condition", _delivery_condition, {"alt": ["paragraph", "list"]})

    # Leave inline placeholders intact until Markdown has parsed emphasis, code
    # and list markers. Only an optional value occupying a whole line needs
    # layout handling: omit an absent item or separate an unindented paragraph.
    lines = []
    for line in template.splitlines():
        item = re.fullmatch(r"[ \t]*(?:[-+*]|[0-9]{1,9}[.)])[ \t]+(\S+)[ \t]*", line)
        placeholder = Template.pattern.fullmatch(item[1] if item else line.strip())
        if placeholder and (key := placeholder["named"] or placeholder["braced"]) in values:
            if not values[key]:
                continue
            if not item and line == line.lstrip() and values[key].startswith("\n"):
                lines.append("")
        lines.append(line)
    tokens = parser.parse("\n".join(lines))
    text_values = {key: escape(value, quote=False).replace("\n", "<br>") for key, value in values.items()}
    tracker_link = f'<a href="{escape(tracker_url)}" style="{_LINK_STYLE}">View filing status and next steps</a>'
    for block in tokens:
        if block.type in {"code_block", "fence"}:
            block.content = Template(block.content).safe_substitute(values)
        inside_link = False
        children = block.children or []
        for index, token in enumerate(children):
            if token.type == "link_open":
                inside_link = True
                token.attrSet("style", _LINK_STYLE)
                if token.attrGet("href") in _TRACKER_LINK_TARGETS:
                    token.attrSet("href", tracker_url)
            elif token.type == "link_close":
                inside_link = False
            elif token.type == "text_special":
                # Escaped punctuation and character references stay literal.
                token.type = "text"
            elif token.type == "text":
                # Insert values only in text nodes, after Markdown has parsed
                # the template. Keep quotes in proxy-owned Jinjava conditions.
                token.type = "html_inline"
                token.content = Template(escape(token.content, quote=False)).safe_substitute(
                    text_values, tracker_url=escape(tracker_url, quote=False) if inside_link else tracker_link
                )
                if index == 0 or children[index - 1].type in {"softbreak", "hardbreak"}:
                    token.content = token.content.removeprefix("<br>")
            elif token.type == "code_inline":
                token.content = Template(token.content).safe_substitute(values)
    return parser.renderer.render(tokens, parser.options, {})


def render_notification_email(field, template, values, timing=None):
    # Callback templates are saved at submission and may run days later.
    # Only the immediate confirmation can use today's holiday guidance.
    if timing and field != "email_confirmation_contents":
        timing = {**timing, "review": {k: v for k, v in timing.get("review", {}).items() if k != "closure_note"}}
    status = {
        "email_confirmation_contents": "submitted",
        "acceptance_contents": "accepted",
        "rejected_contents": "returned",
    }.get(field)
    progress = _progress(status, timing) if status else _neutral_progress(timing)
    safe_body = mark_safe(_markdown_body(template, values))  # nosec
    safe_progress = mark_safe(progress)  # nosec
    return render_to_string(
        "efile/emails/filing_notification.html",
        {"body": safe_body, "progress": safe_progress},
    ).strip()
