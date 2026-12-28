"""What anyone may write on the wiki, against what may reach a page with an access token in it."""

from html.parser import HTMLParser

import pytest

from rs3_workbench.adapters.wiki_html import ALLOWED_TAGS, page_title, plain_text, sanitise
from rs3_workbench.errors import ValidationFailedError

ATTRIBUTES = {
    "alt", "class", "colspan", "data-wiki-anchor", "data-wiki-page", "height", "href", "id",
    "loading", "open", "referrerpolicy", "rel", "rowspan", "scope", "src", "start", "target",
    "title", "value", "width",
}  # fmt: skip


class Reader(HTMLParser):
    """Reads the result back by itself, as a browser would, and notes everything in it."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text = ""
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data: str) -> None:
        self.text += data

    def handle_comment(self, data: str) -> None:
        raise AssertionError(f"a comment got through: {data}")

    def handle_decl(self, decl: str) -> None:
        raise AssertionError(f"a declaration got through: {decl}")

    handle_pi = unknown_decl = handle_decl

    def first(self, tag: str) -> dict[str, str | None]:
        return next(attributes for name, attributes in self.tags if name == tag)


def clean(source: str) -> Reader:
    """Sanitises, and checks what has to hold whatever went in."""
    result = Reader(sanitise(source, "This page"))
    for tag, attributes in result.tags:
        assert tag in ALLOWED_TAGS
        assert set(attributes) <= ATTRIBUTES
        for name in ("href", "src"):
            assert (attributes.get(name) or "https://").startswith(("https://", "http://"))
        if "src" in attributes:
            assert (attributes["src"] or "").startswith("https://")
        assert (attributes.get("id") or "wiki-sec-").startswith("wiki-sec-")
    return result


# ------------------------------------------------------------------------------- attacks


@pytest.mark.parametrize(
    "source",
    [
        "<script>alert(1)</script>",
        "<SCRIPT SRC=https://evil.example/x.js></SCRIPT>",
        "<style>body { display: none }</style>",
        "<iframe src='https://evil.example'>alert(1)</iframe>",
        "<iframe srcdoc='<script>alert(1)</script>'></iframe>",
        "<object data='x'>alert(1)</object>",
        "<embed src='https://evil.example/x.swf'>",
        "<form action='https://evil.example'><input name=token><button>alert(1)</button></form>",
        "<textarea>alert(1)</textarea><select><option>alert(1)</option></select>",
        "<svg onload=alert(1)><script>alert(1)</script><a href='javascript:alert(1)'/></svg>",
        "<math><mtext><style><img src=x onerror=alert(1)></style></mtext></math>",
        "<noscript><p title='</noscript><img src=x onerror=alert(1)>'></noscript>",
        "<template><img src=x onerror=alert(1)></template>",
        "<link rel=stylesheet href='https://evil.example/x.css'>",
        "<meta http-equiv=refresh content='0;url=https://evil.example'>",
        "<base href='https://evil.example/'>",
        "<!-- <img src=x onerror=alert(1)> --><!--><script>alert(1)</script>-->",
        "<?php alert(1) ?><!DOCTYPE x [<!ENTITY y 'alert(1)'>]>",
        "<xmp><img src=x onerror=alert(1)></xmp>",
        "<video><source onerror=alert(1)></video><audio src=x onerror=alert(1)>alert(1)</audio>",
        "<img src='https://evil.example/x.png' onerror=alert(1)>",
        "<img src=x: onerror=alert(1)//><img src onerror=alert(1)>",
        "<div class='navbox'>alert(1)</div><span class='x mw-editsection'>alert(1)</span>",
        "<p class='noprint'>alert(1)</p><div class='toc'>alert(1)</div>",
        "<div class='magnify'>alert(1)</div><p class='mw-empty-elt'>alert(1)</p>",
        "<div style='color: red; DISPLAY : none'>alert(1)</div><div hidden>alert(1)</div>",
    ],
)
def test_nothing_is_left_of_what_could_run_or_is_only_furniture(source: str) -> None:
    result = clean(f"<p>before</p>{source}<p>after</p>")
    assert "alert" not in result.text
    assert "evil" not in sanitise(source, "This page")
    assert not [tag for tag, _ in result.tags if tag == "img"]
    assert result.text.startswith("before")


@pytest.mark.parametrize(
    "href",
    [
        "javascript:alert(1)",
        " \x01JaVaScRiPt:alert(1)",
        "java\tscript:alert(1)",
        "java\nscript:alert(1)",
        "javascript&colon;alert(1)",
        "&#106;avascript:alert(1)",
        "vbscript:msgbox(1)",
        "data:text/html,<script>alert(1)</script>",
        "blob:https://runescape.wiki/x",
        "file:///etc/passwd",
        "https://user:pass@evil.example/",
        "https://runescape.wiki@evil.example/w/Bank",
        "https://evil.example\\@runescape.wiki/w/Bank",
        "https://evil.example\\.runescape.wiki/w/Bank",
        "https://[::1/",
        "https://runescape.wiki:port/w/Bank",
        "",
    ],
)
def test_links_that_are_not_plainly_to_the_web_lose_everything_but_their_text(href: str) -> None:
    result = clean(f'<p>To <a href="{href}" onclick="alert(1)">the bank</a> now</p>')
    assert result.text == "To the bank now"
    assert [tag for tag, _ in result.tags if tag == "a"] == []


@pytest.mark.parametrize(
    "source",
    [
        "https://evil.example/x.png",
        "//evil.example/x.png",
        "http://runescape.wiki/images/x.png",
        "https://runescape.wiki.evil.example/images/x.png",
        "https://evilrunescape.wiki/images/x.png",
        "https://runescape.wiki@evil.example/images/x.png",
        "https://evil.example\\.runescape.wiki/images/x.png",
        "/\\evil.example/x.png",
        "https://runescape.wiki:8443/images/x.png",
        "https://127.0.0.1/x.png",
        "data:image/svg+xml,<svg onload=alert(1)>",
        "javascript:alert(1)",
    ],
)
def test_pictures_come_from_the_wiki_only(source: str) -> None:
    markup = f'<p>x<img src="{source}" srcset="https://evil.example/2x.png 2x">y</p>'
    assert [tag for tag, _ in clean(markup).tags if tag == "img"] == []
    assert "evil" not in sanitise(markup, "This page")


def test_attributes_are_written_anew() -> None:
    result = clean(
        '<div onclick="alert(1)" style="position:fixed;inset:0" srcdoc="x" data-wiki-page="Fake"'
        ' class="scrim wikitable toasts" id="root" contenteditable tabindex="1" xml:base="x"'
        " title='\"><script>alert(1)</script>'>text</div>"
        '<td colspan="9999999">a</td><table><tr><td colspan="2" rowspan="x">b</td></tr></table>'
    )
    title = '"><script>alert(1)</script>'
    expected = {"class": "wikitable", "id": "wiki-sec-root", "title": title}
    assert ("div", expected) in result.tags
    assert [attributes for tag, attributes in result.tags if tag == "td"] == [{}, {"colspan": "2"}]


def test_text_stays_text() -> None:
    source = "<p>&lt;script&gt;alert(1)&lt;/script&gt; &amp;lt; 5 &amp; <foo:bar>6</foo:bar></p>"
    assert "<p>&lt;script&gt;alert(1)&lt;/script&gt; &amp;lt; 5 &amp; 6</p>" in sanitise(
        source, "X"
    )


@pytest.mark.parametrize("source", ["", "  \n", "<!-- nothing -->", "<script>x</script>", "\x00"])
def test_a_page_with_nothing_to_show(source: str) -> None:
    assert "script" not in clean(source).text


def test_nesting_without_end_is_no_problem() -> None:
    for tag in ("div", "b", "foo", "table><tr><td"):
        clean(f"<{tag}>" * 20_000 + "<img src=x onerror=alert(1)>")


# ------------------------------------------------------------------------ what should be kept


def test_an_article_keeps_its_shape() -> None:
    source = """<div class="mw-parser-output">
      <div class="mw-heading mw-heading2"><h2 id="Drop_sources">Drop sources</h2></div>
      <table class="wikitable sortable" style="text-align:center"><caption>Sources</caption>
        <tbody><tr><th scope="col">Source</th><th colspan="2">Rarity</th></tr>
        <tr><td><b>Abyssal demon</b></td><td class="table-yes">1/<sup>1</sup>,024<br/></td></tr>
      </tbody></table>
      <ol start="3"><li value="4">Four</li></ol>
      <details open><summary>More</summary><section>Inside</section></details></div>"""
    result = clean(source)
    assert result.first("h2") == {"id": "wiki-sec-Drop_sources"}
    assert result.first("table") == {"class": "wikitable"}
    assert result.first("th") == {"scope": "col"}
    assert ("th", {"colspan": "2"}) in result.tags
    assert result.first("td") == {}
    assert ("td", {"class": "table-yes"}) in result.tags
    assert result.first("ol") == {"start": "3"}
    assert result.first("li") == {"value": "4"}
    assert result.first("details") == {"open": ""}
    for text in ("Drop sources", "Sources", "Abyssal demon", "1/1,024", "Four", "More", "Inside"):
        assert text in result.text


@pytest.mark.parametrize(
    ("href", "page", "anchor", "leads_to"),
    [
        ("/w/Abyssal_whip", "Abyssal whip", None, "Abyssal_whip"),
        ("https://runescape.wiki/w/Bank", "Bank", None, "Bank"),
        ("http://runescape.wiki/w/Bank", "Bank", None, "Bank"),
        ("//RuneScape.wiki/w/Bank", "Bank", None, "Bank"),
        ("/w/Plague%27s_End/Rewards", "Plague's End/Rewards", None, "Plague's_End/Rewards"),
        ("/w/Items#Trade_%26_lend", "Items", "Trade_&_lend", "Items#Trade_%26_lend"),
        ("/w/Caf%C3%A9_%22x%22", 'Café "x"', None, "Caf%C3%A9_%22x%22"),
        ("#Drops", "This page", "Drops", "This_page#Drops"),
    ],
)  # fmt: skip
def test_links_between_articles_say_which(
    href: str, page: str, anchor: str | None, leads_to: str
) -> None:
    link = clean(f'<a href="{href}" title="Tip" target="_top">x</a>').first("a")
    assert link.pop("data-wiki-page") == page
    assert link.pop("data-wiki-anchor", None) == anchor
    assert link == {
        "href": f"https://runescape.wiki/w/{leads_to}",
        "rel": "noopener noreferrer",
        "title": "Tip",
    }


@pytest.mark.parametrize(
    ("href", "leads_to"),
    [
        ("https://secure.runescape.com/news?a=1&amp;b=2", "https://secure.runescape.com/news?a=1&b=2"),
        ("http://old.example:8080/x", "http://old.example:8080/x"),
        ("/w/Bank?action=history", "https://runescape.wiki/w/Bank?action=history"),
        ("/w/%2e%2e/api.php", "https://runescape.wiki/w/%2e%2e/api.php"),
        ("https://oldschool.runescape.wiki/w/Bank", "https://oldschool.runescape.wiki/w/Bank"),
    ],
)  # fmt: skip
def test_other_links_leave_the_app(href: str, leads_to: str) -> None:
    link = clean(f'<a href="{href}">x</a>').first("a")
    assert link == {"href": leads_to, "target": "_blank", "rel": "noopener noreferrer"}


def test_links_to_nothing_and_around_pictures_are_taken_off() -> None:
    result = clean(
        '<a class="new" href="/w/Nowhere?action=edit&amp;redlink=1">Nowhere</a>'
        '<a href="/w/File:Whip.png"><img src="/images/Whip.png?1"></a>'
    )
    assert [tag for tag, _ in result.tags if tag in {"a", "img"}] == ["img"]
    assert result.text == "Nowhere"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("/images/Whip.png?38ecb", "https://runescape.wiki/images/Whip.png?38ecb"),
        ("//runescape.wiki/images/a%27b.png", "https://runescape.wiki/images/a%27b.png"),
        ("https://maps.runescape.wiki/x.png", "https://maps.runescape.wiki/x.png"),
    ],
)
def test_pictures_from_the_wiki_are_shown(source: str, expected: str) -> None:
    markup = f'<img src="{source}" srcset="/images/2x.png 2x" alt="A &quot;whip&quot;" width="28">'
    assert clean(markup).first("img") == {
        "src": expected,
        "alt": 'A "whip"',
        "loading": "lazy",
        "referrerpolicy": "no-referrer",
        "width": "28",
    }


def test_headings_become_plain_text() -> None:
    assert (
        plain_text("<i>Shadow</i>  of&nbsp;the <b>Storm</b> &amp; more")
        == "Shadow of the Storm & more"
    )
    assert plain_text("") == ""


# ------------------------------------------------------------------------------- titles


@pytest.mark.parametrize(
    ("given", "title"),
    [
        ("abyssal_whip", "Abyssal whip"),
        ("  Plague's  End ", "Plague's End"),
        ("What's Mine is Yours?", "What's Mine is Yours?"),
        ("Update:Patch Notes", "Update:Patch Notes"),
        ("Items#Tradeability", "Items"),
        ("https://runescape.wiki/w/Plague%27s_End#Rewards", "Plague's End"),
        ("https://RUNESCAPE.wiki/w/bank", "Bank"),
        ("//runescape.wiki/w/Bank", "Bank"),
    ],
)
def test_titles_are_written_as_the_wiki_does(given: str, title: str) -> None:
    assert page_title(given) == title


@pytest.mark.parametrize(
    "given",
    [
        " ",
        "_",
        "#Section",
        "https://evil.example/w/Bank",
        "http://runescape.wiki/w/Bank",
        "https://runescape.wiki.evil.example/w/Bank",
        "https://user@runescape.wiki/w/Bank",
        "https://runescape.wiki:8443/w/Bank",
        "https://runescape.wiki\\@evil.example/w/Bank",
        "https://runescape.wiki/api.php?action=query",
        "https://runescape.wiki/w/Bank?action=raw",
        "https://runescape.wiki/w/",
        "https://runescape.wiki/w/%0ABank",
        "https://runescape.wiki/w/%FF",
        "https://runescape.wiki/w/..%2Fapi.php",
        "//evil.example/w/Bank",
        "file:///etc/passwd",
        "https:evil.example",
        "javascript:alert(1)",
        "data:text/html,x",
        "../api.php",
        "Bank/../../api.php",
        "Bank\nHost: evil.example",
        "Bank\x00",
        "Bank\u202eknab",
        "Bank|Whip",
        "<script>",
        "{{Template}}",
        "Bank%00",
        "é" * 128,
    ],
)
def test_anything_else_is_not_a_title(given: str) -> None:
    with pytest.raises(ValidationFailedError):
        page_title(given)
