"""SEL-830: script/style stripping must not miss odd end tags.

CodeQL py/bad-tag-filter (alert #6): naive ``</script>`` / ``</style>``
regexes miss ``</script >``, whitespace-bearing end tags, and mixed case,
so script/style content can leak into extracted text. Self-closing
``<script/>`` / ``<style/>`` must also enter skip mode (AMW review).
"""

from __future__ import annotations

import pytest
from html.parser import HTMLParser

from app.services.awi_representation import (
    ProgressiveRepresentationEngine,
    _ScriptStyleStrippingTextExtractor,
)


def _text(html: str) -> str:
    return ProgressiveRepresentationEngine()._extract_text(html)


def test_strips_script_with_space_before_end_tag_gt() -> None:
    html = "<p>visible</p><script>alert('xss')</script ><p>after</p>"
    assert _text(html) == "visible after"


def test_strips_script_with_tab_and_attrs_in_end_tag() -> None:
    html = "<div>keep</div><script>LEAK_SCRIPT</script\t foo><span>ok</span>"
    assert _text(html) == "keep ok"


def test_strips_uppercase_and_mixed_case_script() -> None:
    html = "<p>hi</p><SCRIPT>LEAK_UPPER</SCRIPT><p>mid</p><Script>LEAK_MIXED</sCrIpT>"
    assert _text(html) == "hi mid"


def test_strips_style_with_space_before_end_tag_gt() -> None:
    html = "<p>body</p><style>.x{color:red}</style ><p>tail</p>"
    assert _text(html) == "body tail"


def test_strips_style_with_tab_and_mixed_case() -> None:
    html = "<em>e</em><STYLE>LEAK_STYLE</style\t bar><b>bold</b>"
    assert _text(html) == "e bold"


def test_normal_html_regression_preserves_readable_text() -> None:
    html = (
        "<html><head><title>T</title>"
        "<script>var x=1;</script>"
        "<style>body{margin:0}</style>"
        "</head><body><h1>Hello</h1><p>World</p></body></html>"
    )
    assert _text(html) == "T Hello World"


def test_self_closing_script_suppresses_until_end_tag() -> None:
    # Reviewer repro: trailing slash is not a true close; content until the
    # matching </script> must not appear (same as main's regex span).
    html = "before<script/>LEAK<script>x</script>after"
    assert _text(html) == "beforeafter"


def test_self_closing_style_suppresses_until_end_tag() -> None:
    html = "before<style/>LEAK<style>y</style>after"
    assert _text(html) == "beforeafter"


def test_self_closing_uppercase_script_and_style() -> None:
    assert _text("before<SCRIPT/>LEAK_G<script>x</script>after") == "beforeafter"
    assert _text("before<STYLE/>LEAK_H<style>y</style>after") == "beforeafter"


def test_self_closing_script_cdata_keeps_literal_style_markup() -> None:
    # Without CDATA mode, "<style>" inside <script/>... is parsed as a real
    # tag and can swallow </script>, dropping trailing text.
    html = 'before<script/>const x="<style>";</script><p>after</p>'
    assert _text(html) == "before after"


def test_self_closing_script_with_space_before_slash_cdata() -> None:
    html = 'before<script />const x="<style>";</script><p>after</p>'
    assert _text(html) == "before after"


def test_self_closing_style_cdata_keeps_literal_script_markup() -> None:
    html = 'before<style/>p::after{content:"<script>"}</style><p>after</p>'
    assert _text(html) == "before after"


def test_self_closing_style_cdata_keeps_angle_bracket_text() -> None:
    html = "before<style/>a<b</style><p>after</p>"
    assert _text(html) == "before after"


def test_hyphenated_script_end_tag_is_not_a_closer() -> None:
    # ``</script-x>`` is a different tag name; it must not close ``<script>``.
    assert _text("<script>a</script-x>LEAK</script>") == ""


def test_hyphenated_style_end_tag_is_not_a_closer() -> None:
    assert _text("<style>a</style-x>LEAK</style>") == ""


def test_attribute_bearing_style_end_tag_keeps_following_text() -> None:
    # Python 3.12 raw-text mode historically misses ``</style foo>``.
    html = "<div>keep</div><style>LEAK</style foo><span>ok</span>"
    assert _text(html) == "keep ok"


def test_malformed_marked_section_does_not_abort_extraction() -> None:
    # Some 3.12 builds raise AssertionError: unknown status keyword 'foo'.
    html = "<p>before</p><![foo]><p>after</p>"
    assert _text(html) == "before after"


def test_parse_marked_section_accepts_unknown_keyword() -> None:
    parser = _ScriptStyleStrippingTextExtractor()
    parser.rawdata = "<![foo]><p>after</p>"
    assert parser.parse_marked_section(0) == len("<![foo]>")


def test_script_inside_iframe_does_not_leak() -> None:
    html = "<iframe><script>LEAK</script></iframe><p>after</p>"
    assert _text(html) == "after"


def test_style_inside_iframe_does_not_leak() -> None:
    html = "<iframe><style>LEAK</style></iframe><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_noembed_does_not_leak() -> None:
    html = "<noembed><script>LEAK</script></noembed><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_noframes_does_not_leak() -> None:
    html = "<noframes><script>LEAK</script></noframes><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_xmp_does_not_leak() -> None:
    html = "<xmp><script>LEAK</script></xmp><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_textarea_does_not_leak() -> None:
    html = "<textarea><script>LEAK</script></textarea><p>after</p>"
    assert _text(html) == "after"


def test_script_inside_title_does_not_leak() -> None:
    html = "<title><script>LEAK</script></title><p>after</p>"
    assert _text(html) == "after"


def test_style_inside_xmp_does_not_leak() -> None:
    html = "<xmp><style>LEAK</style></xmp><p>after</p>"
    assert _text(html) == "after"


def test_iframe_plain_text_still_extracted() -> None:
    html = "<iframe>hello</iframe><p>after</p>"
    assert _text(html) == "hello after"


def test_script_inside_plaintext_does_not_leak() -> None:
    # plaintext consumes the rest of the document as data, so the inner
    # script is not a real tag unless we re-extract.
    html = "<plaintext><script>LEAK</script>after"
    assert _text(html) == "after"


def test_bare_less_than_does_not_recurse() -> None:
    assert _text("a < b") == "a < b"


def test_escaped_script_in_ordinary_text_is_kept() -> None:
    assert _text("<p>&lt;script&gt;text&lt;/script&gt;</p>") == "<script>text</script>"


def test_escaped_script_phrase_in_ordinary_text_is_kept() -> None:
    html = "<p>Use &lt;script&gt; tags carefully &lt;/script&gt; here</p>"
    assert _text(html) == "Use <script> tags carefully </script> here"


def test_escaped_style_in_ordinary_text_is_kept() -> None:
    assert (
        _text("before &lt;style&gt;body{color:red}&lt;/style&gt; after")
        == "before <style>body{color:red}</style> after"
    )


def _simulate_legacy_htmlparser(monkeypatch: pytest.MonkeyPatch) -> None:
    """Older patches parse these containers as normal markup."""
    monkeypatch.setattr(HTMLParser, "CDATA_CONTENT_ELEMENTS", ("script", "style"))
    monkeypatch.setattr(HTMLParser, "RCDATA_CONTENT_ELEMENTS", (), raising=False)
    real_set_cdata_mode = HTMLParser.set_cdata_mode

    def set_cdata_mode(self: HTMLParser, elem: str, *, escapable: bool = False) -> None:
        if elem.lower() not in ("script", "style"):
            return
        try:
            real_set_cdata_mode(self, elem, escapable=escapable)
        except TypeError:
            real_set_cdata_mode(self, elem)

    monkeypatch.setattr(HTMLParser, "set_cdata_mode", set_cdata_mode)


@pytest.mark.parametrize(
    "tag",
    ["iframe", "xmp", "noembed", "noframes", "plaintext", "title", "textarea"],
)
def test_legacy_parser_keeps_escaped_script_inside_normal_markup(
    monkeypatch: pytest.MonkeyPatch, tag: str
) -> None:
    _simulate_legacy_htmlparser(monkeypatch)
    html = f"<{tag}>&lt;script&gt;keep&lt;/script&gt;</{tag}><p>after</p>"
    assert _text(html) == "<script>keep</script> after"


@pytest.mark.parametrize(
    "tag",
    ["iframe", "xmp", "noembed", "noframes", "plaintext", "title", "textarea"],
)
def test_legacy_parser_still_strips_real_script_inside_normal_markup(
    monkeypatch: pytest.MonkeyPatch, tag: str
) -> None:
    _simulate_legacy_htmlparser(monkeypatch)
    html = f"<{tag}><script>LEAK</script>keep</{tag}><p>after</p>"
    assert _text(html) == "keep after"


def test_rcdata_escaped_script_is_kept_and_unescaped_once() -> None:
    # Decoding before the strip makes escaped text look like a real tag.
    assert (
        _text("<title>&lt;script&gt;keep&lt;/script&gt;</title>")
        == "<script>keep</script>"
    )
    assert (
        _text("<textarea>&lt;script&gt;keep&lt;/script&gt;</textarea>")
        == "<script>keep</script>"
    )
    assert _text("<title>&amp;lt;script&amp;gt;</title>") == "&lt;script&gt;"


def test_rawtext_container_does_not_unescape_entities_twice() -> None:
    if "iframe" not in HTMLParser.CDATA_CONTENT_ELEMENTS:
        pytest.skip("this HTMLParser parses iframe as normal markup")
    assert _text("<iframe>a &amp; b</iframe>") == "a &amp; b"
    assert (
        _text("<iframe>&lt;script&gt;keep&lt;/script&gt;</iframe>")
        == "&lt;script&gt;keep&lt;/script&gt;"
    )


def test_rawtext_container_keeps_semicolonless_references() -> None:
    # Re-parsing raw container text must not rewrite ``&amp`` / ``&#38``
    # into semicolon-terminated references.
    if "iframe" not in HTMLParser.CDATA_CONTENT_ELEMENTS:
        pytest.skip("this HTMLParser parses iframe as normal markup")
    assert _text("<iframe>a &amp b &#38 c &#x26 d</iframe>") == (
        "a &amp b &#38 c &#x26 d"
    )
    if "xmp" in HTMLParser.CDATA_CONTENT_ELEMENTS:
        assert _text("<xmp>a &amp b</xmp>") == "a &amp b"
    assert _text("<iframe>a &amp; b &#38; c</iframe>") == "a &amp; b &#38; c"


def test_rcdata_still_unescapes_semicolonless_references_once() -> None:
    if "title" not in getattr(HTMLParser, "RCDATA_CONTENT_ELEMENTS", ()):
        pytest.skip("this HTMLParser parses title as normal markup")
    assert _text("<title>a &amp b &#38 c</title>") == "a & b & c"


def test_self_closed_rcdata_keeps_escaped_script() -> None:
    if "title" not in getattr(HTMLParser, "RCDATA_CONTENT_ELEMENTS", ()):
        pytest.skip("this HTMLParser parses title as normal markup")
    html = "<title/>&lt;script&gt;keep&lt;/script&gt;</title><p>after</p>"
    assert _text(html) == "<script>keep</script> after"


def test_legacy_simulation_tolerates_missing_rcdata_attribute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Python 3.13.5 has no HTMLParser.RCDATA_CONTENT_ELEMENTS attribute.
    monkeypatch.delattr(HTMLParser, "RCDATA_CONTENT_ELEMENTS", raising=False)
    _simulate_legacy_htmlparser(monkeypatch)
    html = "<title>&lt;script&gt;keep&lt;/script&gt;</title><p>after</p>"
    assert _text(html) == "<script>keep</script> after"


@pytest.mark.parametrize("tag", ["title", "textarea", "iframe"])
def test_deeply_nested_raw_containers_strip_script_without_recursion(
    tag: str,
) -> None:
    html = (
        "<p>safe</p>"
        + f"<{tag}>" * 900
        + "<script>LEAK</script>keep"
        + f"</{tag}>" * 900
        + "<p>after</p>"
    )
    assert _text(html) == "safe keep after"


def test_quoted_gt_in_script_end_tag_attribute_does_not_leak() -> None:
    # The quoted ``>`` is inside the end-tag attribute, so the closer ends at
    # the following ``>``. Text after that completed closer stays visible.
    html = '<script>a</script foo=">">LEAK</script><p>after</p>'
    assert _text(html) == "LEAK after"


def test_multiline_rawtext_reference_lookup_is_linear() -> None:
    # Force the reparsing path even on legacy HTMLParser implementations.
    # Counting find() calls is deterministic and avoids timing assumptions.
    class CountingText(str):
        newline_searches = 0

        def find(self, sub: str, *args: int) -> int:
            if sub == "\n":
                type(self).newline_searches += 1
            return super().find(sub, *args)

    class CountingParser(_ScriptStyleStrippingTextExtractor):
        def _source_index(self) -> int:
            self.rawdata = CountingText(self.rawdata)
            return super()._source_index()

    parser = CountingParser(convert_charrefs=False)
    parser.feed("before\n" + ("&amp\n" * 100) + "after")
    parser.close()
    assert parser.text() == "before " + ("&amp " * 100) + "after"
    # A monotonic cursor advances once per newline, not once per reference.
    assert CountingText.newline_searches == 100


def test_source_reference_after_incremental_feed_keeps_spelling() -> None:
    parser = _ScriptStyleStrippingTextExtractor(convert_charrefs=False)
    parser.feed("before\nmid ")
    parser.feed("&amp next\n&#38 end &amp;")
    parser.close()
    assert parser.text() == "before mid &amp next &#38 end &amp;"



def test_nested_rawtext_reference_across_feeds_and_close() -> None:
    parser = _ScriptStyleStrippingTextExtractor(convert_charrefs=False)
    for chunk in (
        "before\n<iframe>",
        "<iframe>\n&amp",
        " next&#38",
        "</iframe>\n",
        "&#x26 end</iframe>",
        " &am",
        "p",
    ):
        parser.feed(chunk)
    parser.close()
    assert parser.text() == "before &amp next&#38 &#x26 end &amp"
