"""SEL-830: script/style stripping must not miss odd end tags.

CodeQL py/bad-tag-filter (alert #6): naive ``</script>`` / ``</style>``
regexes miss ``</script >``, whitespace-bearing end tags, and mixed case,
so script/style content can leak into extracted text.
"""

from __future__ import annotations

from app.services.awi_representation import ProgressiveRepresentationEngine


def _text(html: str) -> str:
    return ProgressiveRepresentationEngine()._extract_text(html)


def test_strips_script_with_space_before_end_tag_gt() -> None:
    html = "<p>visible</p><script>alert('xss')</script ><p>after</p>"
    out = _text(html)
    assert "alert" not in out
    assert "xss" not in out
    assert "visible" in out
    assert "after" in out


def test_strips_script_with_tab_and_attrs_in_end_tag() -> None:
    html = "<div>keep</div><script>LEAK_SCRIPT</script\t foo><span>ok</span>"
    out = _text(html)
    assert "LEAK_SCRIPT" not in out
    assert "keep" in out
    assert "ok" in out


def test_strips_uppercase_and_mixed_case_script() -> None:
    html = "<p>hi</p><SCRIPT>LEAK_UPPER</SCRIPT><p>mid</p><Script>LEAK_MIXED</sCrIpT>"
    out = _text(html)
    assert "LEAK_UPPER" not in out
    assert "LEAK_MIXED" not in out
    assert "hi" in out
    assert "mid" in out


def test_strips_style_with_space_before_end_tag_gt() -> None:
    html = "<p>body</p><style>.x{color:red}</style ><p>tail</p>"
    out = _text(html)
    assert "color" not in out
    assert ".x" not in out
    assert "body" in out
    assert "tail" in out


def test_strips_style_with_tab_and_mixed_case() -> None:
    html = "<em>e</em><STYLE>LEAK_STYLE</style\t bar><b>bold</b>"
    out = _text(html)
    assert "LEAK_STYLE" not in out
    assert "e" in out
    assert "bold" in out


def test_normal_html_regression_preserves_readable_text() -> None:
    html = (
        "<html><head><title>T</title>"
        "<script>var x=1;</script>"
        "<style>body{margin:0}</style>"
        "</head><body><h1>Hello</h1><p>World</p></body></html>"
    )
    out = _text(html)
    assert "var x" not in out
    assert "margin" not in out
    assert "Hello" in out
    assert "World" in out
    # Title is readable text content; keep whatever the extractor already did.
    assert "T" in out or "Hello" in out
