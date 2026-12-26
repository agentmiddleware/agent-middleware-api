"""
AWI Progressive Representation Engine — Phase 7
==============================================
Based on arXiv:2506.10953v1 - "Build the web for agents, not agents for the web"

Provides progressive information transfer: agents request exactly the
representation they need (summary, embedding, low-res, etc.) instead of
full DOM/screenshots. This reduces bandwidth and processing time.
"""

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
from typing import Any

from ..schemas.awi import AWIRepresentationType

# Older CPython HTMLParser builds only recognize ``</script>`` / ``</style>``
# (optional whitespace) while in raw-text mode, so ``</script\t foo>`` never
# closes the element and the rest of the page is dropped. Rewrite those end
# tags before parsing so 3.11–3.13 agree with 3.14. A hyphen is still part of
# the tag name (``</script-x>`` is not a script end tag).
_SCRIPT_STYLE_END_TAG = re.compile(
    r"</(?P<tag>script|style)(?=[\t\n\f\r />]|$)"
    r"(?:[^>\"']|\"[^\"]*\"|'[^']*')*>",
    re.IGNORECASE,
)
# HTMLParser reports the reference name only. Recover the source spelling so a
# semicolonless ``&amp`` or ``&#38`` is not rewritten with a trailing semicolon.
_NAMED_REFERENCE = re.compile(r"&[A-Za-z][-.A-Za-z0-9]*;?")
_CHAR_REFERENCE = re.compile(r"&#(?:[0-9]+|[xX][0-9A-Fa-f]+);?")


def _class_treats_tag_as_rawtext(tag: str) -> bool:
    """True when HTMLParser leaves ``<rawprobe>`` inside tag unparsed."""
    seen: list[str] = []

    class _Probe(HTMLParser):
        def handle_starttag(
            self, name: str, attrs: list[tuple[str, str | None]]
        ) -> None:
            if name == "rawprobe":
                seen.append(name)

    probe = _Probe()
    probe.feed(f"<{tag}><rawprobe></rawprobe></{tag}>")
    probe.close()
    return "rawprobe" not in seen


def _rawtext_containers_for(parser_cls: type[HTMLParser]) -> frozenset[str]:
    """Containers this HTMLParser build emits as raw text or RCDATA.

    Older supported patches parse iframe, xmp, noembed, noframes, plaintext,
    and sometimes title and textarea as normal markup. Reading the running
    class keeps re-parsing limited to elements that actually arrive as data.
    script and style are skipped separately.
    """
    cdata = getattr(parser_cls, "CDATA_CONTENT_ELEMENTS", ()) or ()
    rcdata = getattr(parser_cls, "RCDATA_CONTENT_ELEMENTS", ()) or ()
    tags = {
        tag.lower()
        for tag in (*tuple(cdata), *tuple(rcdata))
        if tag.lower() not in ("script", "style")
    }
    # plaintext is raw text on some builds and is not always listed above.
    if _class_treats_tag_as_rawtext("plaintext"):
        tags.add("plaintext")
    return frozenset(tags)


def _rcdata_containers_for(parser_cls: type[HTMLParser]) -> frozenset[str]:
    rcdata = getattr(parser_cls, "RCDATA_CONTENT_ELEMENTS", ()) or ()
    return frozenset(tag.lower() for tag in tuple(rcdata))


def _normalize_script_style_end_tags(html: str) -> str:
    return _SCRIPT_STYLE_END_TAG.sub(
        lambda match: f"</{match.group('tag').lower()}>",
        html,
    )


class _ScriptStyleStrippingTextExtractor(HTMLParser):
    """Collect readable text while dropping script/style element content.

    Replaces the previous regex strip in ``_extract_text``, which missed end
    tags such as ``</script >``, ``</script\\t...>``, and mixed-case forms
    (CodeQL py/bad-tag-filter / SEL-830).
    """

    def __init__(
        self, *, convert_charrefs: bool = True, defer_rawtext: bool = False
    ) -> None:
        super().__init__(convert_charrefs=convert_charrefs)
        self._parts: list[str | list[str]] = []
        self._skip_depth = 0
        self._skip_tag: str | None = None
        self._rawtext_depth = 0
        self._rawtext_tag: str | None = None
        self._raw_chunks: list[str] = []
        self._rawtext_unescape = False
        self._saved_convert_charrefs = convert_charrefs
        self._defer_rawtext = defer_rawtext
        self._deferred: list[tuple[list[str], str, bool]] = []
        self._containers = _rawtext_containers_for(type(self))
        self._rcdata = _rcdata_containers_for(type(self))
        self._reset_source_position()

    def _reset_source_position(self) -> None:
        # HTMLParser's rawdata buffer starts at getpos() just before feed/close.
        # Retain a monotonic line cursor so resolving references cannot rescan
        # every prior line for each reference in an untrusted document.
        self._source_lineno, offset = self.getpos()
        self._source_line_start = -offset

    def feed(self, data: str) -> None:
        self._reset_source_position()
        super().feed(_normalize_script_style_end_tags(data))

    def close(self) -> None:
        self._reset_source_position()
        super().close()
        self._flush_rawtext()

    def parse_marked_section(self, i: int, report: int = 1) -> int:
        """Tolerate ``<![foo]>`` instead of raising on unknown keywords.

        Some Python 3.12 HTML parsers raise AssertionError ("unknown status
        keyword") on a malformed marked section. Consume it through the next
        '>' so extraction continues.
        """
        rawdata = self.rawdata
        if rawdata[i : i + 3] != "<![":
            return -1
        j = rawdata.find(">", i + 3)
        if j < 0:
            return -1
        return j + 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_depth:
            # Script/style are CDATA in HTML; nested starts while skipping are
            # ignored so a later matching end tag still closes the region.
            return
        if tag in ("script", "style"):
            self._skip_tag = tag
            self._skip_depth = 1
            return
        if tag in self._containers and self._rawtext_depth == 0:
            # This parser build emits inner markup as data for these tags.
            self._begin_rawtext(tag)
        self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth:
            if tag == self._skip_tag:
                self._skip_depth = 0
                self._skip_tag = None
            return
        if self._rawtext_depth and tag == self._rawtext_tag:
            self._flush_rawtext()
        self._parts.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # A trailing slash does not self-close script/style in HTML; treat like
        # a start tag so following content is suppressed until the real end tag.
        # HTMLParser does not enter CDATA/raw-text mode for start-end tags, so
        # set it here; otherwise markup like ``"<style>"`` inside a ``<script/>``
        # body is parsed as real tags and the matching end tag never closes skip.
        if self._skip_depth:
            return
        if tag in ("script", "style"):
            self._skip_tag = tag
            self._skip_depth = 1
            self.set_cdata_mode(tag)
            return
        if tag in self._containers and self._rawtext_depth == 0:
            self._begin_rawtext(tag)
            # Start-end tags do not enter raw-text mode by themselves.
            self._set_container_cdata_mode(tag)
            return
        self._parts.append(" ")

    def handle_entityref(self, name: str) -> None:
        self._handle_reference(self._source_reference(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        self._handle_reference(self._source_reference(f"&#{name};"))

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        # Buffer raw container text and re-extract once at the end tag.
        # Ordinary page text can contain decoded ``&lt;script&gt;``; that must
        # stay visible and must not be re-parsed as real markup. Elements this
        # parser treats as normal markup never enter the buffer.
        if self._rawtext_depth:
            self._raw_chunks.append(data)
            return
        self._parts.append(data)

    def _begin_rawtext(self, tag: str) -> None:
        self._rawtext_tag = tag
        self._rawtext_depth = 1
        self._raw_chunks = []
        self._rawtext_unescape = tag in self._rcdata
        if self._rawtext_unescape:
            # Keep RCDATA entities encoded until script/style tags are
            # stripped, then unescape once. Decoding first makes
            # ``&lt;script&gt;`` indistinguishable from a real tag.
            self.convert_charrefs = False

    def _set_container_cdata_mode(self, tag: str) -> None:
        escapable = tag in self._rcdata
        try:
            self.set_cdata_mode(tag, escapable=escapable)
        except TypeError:
            self.set_cdata_mode(tag)

    def _source_index(self) -> int:
        """Absolute index of the reference HTMLParser is currently reporting."""
        rawdata = self.rawdata
        while self._source_lineno < self.lineno:
            newline = rawdata.find("\n", max(0, self._source_line_start))
            if newline < 0:
                return -1
            self._source_line_start = newline + 1
            self._source_lineno += 1
        return self._source_line_start + self.offset

    def _source_reference(self, fallback: str) -> str:
        """Return the reference as written, including a missing semicolon."""
        index = self._source_index()
        rawdata = self.rawdata
        if index < 0 or not rawdata.startswith("&", index):
            return fallback
        pattern = (
            _CHAR_REFERENCE if rawdata.startswith("&#", index) else _NAMED_REFERENCE
        )
        match = pattern.match(rawdata, index)
        return match.group(0) if match else fallback

    def _handle_reference(self, raw: str) -> None:
        if self._skip_depth:
            return
        if self._rawtext_depth:
            self._raw_chunks.append(raw)
            return
        # convert_charrefs=False is the raw re-extract pass: keep entities
        # encoded so the caller can unescape RCDATA exactly once.
        self._parts.append(raw if not self.convert_charrefs else unescape(raw))

    def _flush_rawtext(self) -> None:
        if not self._rawtext_depth:
            return
        raw = "".join(self._raw_chunks)
        unescape_once = self._rawtext_unescape
        self._rawtext_depth = 0
        self._rawtext_tag = None
        self._raw_chunks = []
        self._rawtext_unescape = False
        self.convert_charrefs = self._saved_convert_charrefs
        if not raw:
            return
        if self._defer_rawtext:
            slot: list[str] = []
            self._parts.append(slot)
            self._deferred.append((slot, raw, unescape_once))
            return
        data = _reextract_raw_text(raw, unescape_once=unescape_once)
        if data:
            self._parts.append(data)

    def text(self) -> str:
        flat: list[str] = []
        for part in self._parts:
            if isinstance(part, list):
                flat.append(part[0] if part else "")
            else:
                flat.append(part)
        return re.sub(r"\s+", " ", "".join(flat)).strip()


def _reextract_raw_text(raw: str, *, unescape_once: bool) -> str:
    """Re-extract one raw-container payload with an explicit work stack.

    Nested title/textarea/iframe payloads used to recurse through
    ``_flush_rawtext`` and overflow the Python call stack. Each deferred
    extractor records child payloads; this loop resolves them iteratively.
    """
    root: list[str] = []
    stack: list[
        tuple[
            str,
            str,
            _ScriptStyleStrippingTextExtractor | None,
            bool,
            list[str],
        ]
    ] = [("run", raw, None, unescape_once, root)]
    while stack:
        kind, html, extractor, unescape_flag, slot = stack.pop()
        if kind == "run":
            current = _ScriptStyleStrippingTextExtractor(
                convert_charrefs=False, defer_rawtext=True
            )
            current.feed(html)
            current.close()
            if current._deferred:
                stack.append(("finish", "", current, unescape_flag, slot))
                for child_slot, child_raw, child_unescape in reversed(
                    current._deferred
                ):
                    stack.append(("run", child_raw, None, child_unescape, child_slot))
            else:
                text = current.text()
                if unescape_flag:
                    text = unescape(text)
                slot.append(text)
            continue
        assert extractor is not None
        text = extractor.text()
        if unescape_flag:
            text = unescape(text)
        slot.append(text)
    return root[0] if root else ""


class ProgressiveRepresentationEngine:
    """
    Engine for generating progressive representations of web page state.

    Based on the paper's principle: "Progressive information transfer" -
    agents should request exactly the representation they need instead of
    receiving full DOM or screenshots every time.
    """

    def __init__(self):
        self._representation_cache: dict[str, dict[str, Any]] = {}

    async def generate_representation(
        self,
        session_id: str,
        representation_type: AWIRepresentationType,
        page_state: dict[str, Any],
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Generate a specific representation from page state.

        Args:
            session_id: The AWI session ID
            representation_type: Type of representation to generate
            page_state: Current page state (DOM, etc.)
            options: Optional parameters for representation generation

        Returns:
            Representation content and metadata
        """
        options = options or {}

        generator_map = {
            AWIRepresentationType.FULL_DOM: self._generate_full_dom,
            AWIRepresentationType.SUMMARY: self._generate_summary,
            AWIRepresentationType.EMBEDDING: self._generate_embedding,
            AWIRepresentationType.LOW_RES_SCREENSHOT: self._generate_low_res_screenshot,
            AWIRepresentationType.ACCESSIBILITY_TREE: self._generate_accessibility_tree,
            AWIRepresentationType.JSON_STRUCTURE: self._generate_json_structure,
            AWIRepresentationType.TEXT_EXTRACTION: self._generate_text_extraction,
        }

        generator = generator_map.get(representation_type)
        if not generator:
            return {
                "error": f"Unsupported representation type: {representation_type}",
                "representation_type": representation_type.value,
            }

        representation_id = f"rep-{uuid.uuid4().hex[:12]}"
        start_time = datetime.now(timezone.utc)

        content = await generator(page_state, options)

        generation_time = (datetime.now(timezone.utc) - start_time).total_seconds()

        result = {
            "representation_id": representation_id,
            "session_id": session_id,
            "representation_type": representation_type.value,
            "content": content,
            "metadata": {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "generation_time_ms": int(generation_time * 1000),
                "size_bytes": self._estimate_size(content),
                "options": options,
            },
        }

        cache_key = f"{session_id}:{representation_type.value}"
        self._representation_cache[cache_key] = result

        return result

    async def _generate_full_dom(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate full DOM representation."""
        return {
            "type": "full_dom",
            "html": page_state.get("html", ""),
            "title": page_state.get("title", ""),
            "url": page_state.get("url", ""),
            "elements": page_state.get("elements", []),
        }

    async def _generate_summary(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate a concise summary of the page."""
        max_length = options.get("max_length", 500)
        html = page_state.get("html", "")

        text_content = self._extract_text(html)
        if len(text_content) > max_length:
            text_content = text_content[:max_length] + "..."

        return {
            "type": "summary",
            "title": page_state.get("title", ""),
            "url": page_state.get("url", ""),
            "summary": text_content,
            "element_count": len(page_state.get("elements", [])),
            "forms_count": page_state.get("forms_count", 0),
            "links_count": page_state.get("links_count", 0),
        }

    async def _generate_embedding(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate a simulated embedding of the page content.

        Not a semantic model: each 10-character chunk maps to a float in
        [0, 1) taken from its SHA-256 digest, so the vector is stable across
        processes (unlike Python's per-process salted hash()) and labelled
        ``simulated``.
        """
        embedding_model = options.get("embedding_model", "default")
        html = page_state.get("html", "")

        text_content = self._extract_text(html)

        mock_embedding = [
            int.from_bytes(
                hashlib.sha256(text_content[i : i + 10].encode("utf-8")).digest()[:8],
                "big",
            )
            / 2**64
            for i in range(0, min(len(text_content), 1536), 10)
        ]

        return {
            "type": "embedding",
            "model": embedding_model,
            "simulated": True,
            "dimension": len(mock_embedding),
            "vector": mock_embedding[:768]
            if len(mock_embedding) > 768
            else mock_embedding,
            "text_length": len(text_content),
        }

    async def _generate_low_res_screenshot(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate a low-resolution representation."""
        quality = options.get("quality", "low")
        max_width = options.get("max_width", 640)

        return {
            "type": "low_res_screenshot",
            "format": "base64_png",
            "quality": quality,
            "max_width": max_width,
            "placeholder": "[Screenshot data - base64 encoded]",
            "size_hint": "small",
            "text_overlay": self._extract_text(page_state.get("html", ""))[:200],
        }

    async def _generate_accessibility_tree(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate an accessibility tree representation."""
        elements = page_state.get("elements", [])

        accessible_elements = []
        for el in elements:
            accessible_elements.append(
                {
                    "role": el.get("role", "unknown"),
                    "name": el.get("name", el.get("text", "")),
                    "state": el.get("state", {}),
                    "actions": el.get("actions", []),
                }
            )

        return {
            "type": "accessibility_tree",
            "element_count": len(accessible_elements),
            "tree": accessible_elements[:100],
            "focused_element": page_state.get("focused_element"),
        }

    async def _generate_json_structure(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Generate a JSON-serializable structure of the page."""
        max_depth = options.get("max_depth", 5)

        def sanitize(obj: Any, depth: int = 0) -> Any:
            if depth > max_depth:
                return "..."
            if isinstance(obj, dict):
                return {k: sanitize(v, depth + 1) for k, v in list(obj.items())[:20]}
            if isinstance(obj, list):
                return [sanitize(item, depth + 1) for item in obj[:50]]
            if isinstance(obj, str) and len(obj) > 1000:
                return obj[:1000] + "..."
            return obj

        return {
            "type": "json_structure",
            "structure": sanitize(page_state),
            "depth": max_depth,
        }

    async def _generate_text_extraction(
        self, page_state: dict[str, Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        """Extract plain text from the page."""
        html = page_state.get("html", "")
        text = self._extract_text(html)

        max_length = options.get("max_length", 10000)
        if len(text) > max_length:
            text = text[:max_length] + "..."

        return {
            "type": "text_extraction",
            "text": text,
            "character_count": len(text),
            "word_count": len(text.split()),
            "url": page_state.get("url", ""),
        }

    def _extract_text(self, html: str) -> str:
        """Extract readable text from HTML, dropping script/style content."""
        extractor = _ScriptStyleStrippingTextExtractor()
        extractor.feed(html)
        extractor.close()
        return extractor.text()

    def _estimate_size(self, content: Any) -> int:
        """Estimate the byte size of content."""
        if isinstance(content, str):
            return len(content.encode("utf-8"))
        return len(json.dumps(content).encode("utf-8"))

    def get_cached_representation(
        self, session_id: str, representation_type: AWIRepresentationType
    ) -> dict[str, Any] | None:
        """Get a cached representation if available."""
        cache_key = f"{session_id}:{representation_type.value}"
        return self._representation_cache.get(cache_key)


_awi_representation: ProgressiveRepresentationEngine | None = None


def get_awi_representation() -> ProgressiveRepresentationEngine:
    """Get singleton representation engine instance."""
    global _awi_representation
    if _awi_representation is None:
        _awi_representation = ProgressiveRepresentationEngine()
    return _awi_representation
