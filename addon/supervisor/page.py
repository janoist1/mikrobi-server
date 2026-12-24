"""HTML in which text cannot become markup, and the frame around every page.

    tag("p", text, tag("a", "Tovább", href="memory"))

A child of a tag is escaped unless a tag made it, and so is every attribute. Links are relative and
all pages are in one folder, because the ingress puts a path of its own in front of them.
"""

from base64 import b64encode
from hashlib import sha256
from html import escape

CSS = """
:root{color-scheme:light dark}
body{font:1rem/1.5 system-ui;margin:0 auto;max-width:44rem;padding:1rem;overflow-wrap:anywhere}
nav{display:flex;flex-wrap:wrap;gap:1rem;border-bottom:1px solid #8888;padding-bottom:.5rem}
nav a{padding:.4rem 0}nav a[aria-current]{font-weight:700;text-decoration:none;color:inherit}
h1{font-size:1.5rem}h2{font-size:1.2rem;margin-top:2rem}
dl{display:grid;grid-template-columns:minmax(8rem,2fr) 3fr;gap:.3rem 1rem}dd{margin:0}
article{border:1px solid #8888;border-radius:.5rem;padding:.5rem 1rem;margin:1rem 0}
article p{margin:.3rem 0;white-space:pre-wrap}
input,select,button{font:inherit;min-height:2.75rem;padding:.3rem .8rem;box-sizing:border-box}
input[type=text],input[type=search]{width:100%}input[type=number]{width:8rem}
form{margin:.5rem 0}.row{display:flex;flex-wrap:wrap;gap:.5rem;align-items:end}
.danger{color:#c22;border:1px solid #c22;background:none;border-radius:.3rem}
@media(prefers-color-scheme:dark){.danger{color:#ff8a8a;border-color:#ff8a8a}}
small{opacity:.75}.notice{border-left:.3rem solid #888;padding:.3rem .8rem}
"""
STYLE = b64encode(sha256(CSS.encode()).digest()).decode()
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        f"default-src 'none'; style-src 'sha256-{STYLE}'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'self'"
    ),
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}
VOID = frozenset({"input", "meta"})
PAGES = {
    ".": "Állapot",
    "conversations": "Beszélgetések",
    "memory": "Amire emlékszik",
    "hearing": "Hallás",
}


class Html(str):
    """Markup that tag() has made."""

    __slots__ = ()


def tag(element: str, /, *children: str, **attributes: str | bool) -> Html:
    """`class_` stands for class. An attribute that is False is left out."""
    shown = "".join(
        f" {key.strip('_').replace('_', '-')}" + ("" if value is True else f'="{escape(value)}"')
        for key, value in attributes.items()
        if value is not False
    )
    if element in VOID:
        return Html(f"<{element}{shown}>")
    return Html(f"<{element}{shown}>{joined(*children)}</{element}>")


def joined(*children: str) -> Html:
    return Html("".join(c if isinstance(c, Html) else escape(c) for c in children))


def described(rows: dict[str, str]) -> Html:
    return tag("dl", *(joined(tag("dt", name), tag("dd", rows[name])) for name in rows))


def hidden(**fields: str) -> Html:
    return joined(
        *(tag("input", type="hidden", name=name, value=value) for name, value in fields.items())
    )


def framed(here: str, *content: str) -> str:
    """The whole document. `here` is one of PAGES."""
    links = (
        tag("a", title, href=path, aria_current="page" if path == here else False)
        for path, title in PAGES.items()
    )
    head = tag(
        "head",
        tag("meta", charset="utf-8"),
        tag("meta", name="viewport", content="width=device-width, initial-scale=1"),
        tag("title", f"Mikrobi · {PAGES[here]}"),
        Html(f"<style>{CSS}</style>"),
    )
    body = tag("body", tag("nav", *links), tag("main", tag("h1", PAGES[here]), *content))
    return "<!doctype html>" + tag("html", head, body, lang="hu")
