"""Independent fail-closed EPUB XHTML text coverage audit.

A strict ElementTree inventory is compared with the HTMLParser chapter output.
Only the supported textual subset may be certified; unsupported semantics block.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import posixpath
import re
import unicodedata
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from .markdown_integrity import STRIKE_PATTERN, ORDINAL_SUP_PATTERN, UNDERLINE_PATTERN

COVERAGE_PATH = "source-coverage.json"
VALIDATOR = "epub-xhtml-text-v1"
TEXT_MEDIA = {"application/xhtml+xml", "text/html"}
BLOCKS = {"body", "section", "article", "div", "dl", "dt", "dd", "p", "li", "blockquote",
          "pre", "h1", "h2", "h3", "h4", "h5", "h6", "header", "footer"}
UNSUPPORTED = {"img", "table", "figure", "figcaption", "aside", "sup",
               "sub", "math", "ruby", "audio", "video", "svg", "script",
               "style", "nav", "ol", "iframe", "object", "canvas",
               "form", "input", "button"}
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
# The same deliberately narrow, unambiguous subset is used by the extractor
# and EPUB renderer. Relative EPUB targets require source-to-output remapping.
LINK_RE = re.compile(r"\[([^\[\]\n]+)\]\(((?:https?://|mailto:)[^\s()\[\]]+|#[A-Za-z_][A-Za-z0-9_.:-]*)\)")
SAFE_HREF_RE = re.compile(r"(?:https?://|mailto:)[^\s()\[\]]+\Z")
# A bare *subdomain* is unambiguously an external website; two-label names
# like chapter.xhtml can instead be relative EPUB resources. Never guess a
# scheme for relative paths, fragments, ports, or arbitrary pseudo-TLDs.
BARE_PUBLIC_SUBDOMAIN_RE = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){2,}"
    r"(?:com|net|org|edu|gov|io|dev|app|co|uk|ru|me|info|biz)\Z",
    re.IGNORECASE,
)

LOCAL_HREF_RE = re.compile(
    r"(?:(?P<file>[A-Za-z0-9_.-]+\.(?:xhtml|html|htm)))?#"
    r"(?P<fragment>[A-Za-z_][A-Za-z0-9_.:-]*)\Z"
)


def canonical_external_href(href: str) -> str | None:
    """Keep explicit URLs Markdown-safe and resolve unambiguous bare websites.

    A bare public subdomain becomes HTTPS. Otherwise percent-encode literal
    parentheses in explicit URLs and reject unsupported relative EPUB links
    or ambiguous destinations.
    """
    if BARE_PUBLIC_SUBDOMAIN_RE.fullmatch(href):
        # Some EPUB author-credit links omit a URL scheme. Treat only bare
        # public subdomains as external HTTPS; the source bytes stay intact.
        return "https://" + href
    candidate = href.replace("(", "%28").replace(")", "%29")
    return candidate if SAFE_HREF_RE.fullmatch(candidate) else None


def standalone_image_reference(attrs: dict) -> tuple[str, str] | None:
    """Preserve remote image destinations as inert links, not remote resources."""
    if set(attrs) - {"src", "alt", "width", "height", "align", "title"}:
        raise SourceCoverageError("unsupported standalone HTML image attributes")
    src = attrs.get("src") or ""
    alt = (attrs.get("alt") or "").strip()
    title = (attrs.get("title") or "").strip()
    if title and title != alt:
        raise SourceCoverageError("standalone HTML image title requires explicit handling")
    if not src and not alt and not title:
        return None
    href = canonical_external_href(src) if src.startswith(("https://", "http://")) else None
    if not href or not re.match(r"https?://[^/\s?#]+", href):
        raise SourceCoverageError("standalone HTML image requires a safe external URL")
    label = re.sub(r"\s+", " ", alt) or "Image"
    if any(c in label for c in "[]*\x60~" + chr(92)):
        raise SourceCoverageError("unsupported standalone HTML image alternative text markup")
    return label, href


def _canonical_href(href: str, document_path: str) -> str:
    external = canonical_external_href(href)
    if external is not None:
        return external
    local = LOCAL_HREF_RE.fullmatch(href)
    if (local is None or
            (local.group("file") and local.group("file") != posixpath.basename(document_path))):
        raise SourceCoverageError(f"{document_path}: unsupported anchor destination {href!r}")
    return "#" + local.group("fragment")
ALLOWED_BODY = BLOCKS | {"a", "br", "hr", "ul", "span", "em", "i", "strong", "b", "code"}


class SourceCoverageError(ValueError):
    """Cannot prove complete coverage of the EPUB's supported text."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _name(tag: str) -> str:
    if not isinstance(tag, str):
        raise SourceCoverageError("XML comments or processing instructions in body are unsupported")
    return tag.rsplit("}", 1)[-1].lower()


def _tokens(text: str) -> list[str]:
    return re.findall(r"\w+|[^\w\s]", unicodedata.normalize("NFC", text))


def _reference(raw: bytes, path: str, *, allow_toc: bool = False, allow_svg: bool = False) -> tuple[list[str], int]:
    """Inventory prose directly from XHTML XML, not the chapter extraction code."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SourceCoverageError(f"{path}: XHTML cannot be parsed as XML: {exc}") from exc
    bodies = [node for node in root.iter() if _name(node.tag) == "body"]
    if len(bodies) != 1:
        raise SourceCoverageError(f"{path}: XHTML must have exactly one body")
    parts: list[str] = []
    count = 0
    def visit(node: ET.Element) -> None:
        nonlocal count
        tag = _name(node.tag)
        if (tag == "nav" and allow_toc) or (tag == "svg" and allow_svg):
            # Subtrees have already passed independent structural/target checks.
            # Their content is not prose: the output builder regenerates the TOC
            # and the source cover asset is carried separately.
            parts.append(" ")
            return
        if tag in UNSUPPORTED or tag not in ALLOWED_BODY:
            raise SourceCoverageError(f"{path}: unsupported semantic element <{tag}>")
        if tag == "hr":
            if len(node) or (node.text or "").strip():
                raise SourceCoverageError(f"{path}: non-empty scene break")
            parts.append(" \uf8ff ")
        if tag == "a":
            href = node.attrib.get("href", "")
            if href:
                canonical = _canonical_href(href, path)
                if canonical.startswith("#"):
                    targets = [element for element in root.iter()
                               if element.attrib.get("id") == canonical[1:]]
                    if len(targets) != 1:
                        raise SourceCoverageError(f"{path}: missing or duplicate local fragment {canonical!r}")
                    if _name(targets[0].tag) not in {"p", "div", "li", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6"}:
                        raise SourceCoverageError(
                            f"{path}: unsupported local fragment target element {_name(targets[0].tag)}"
                        )
        for key, value in node.attrib.items():
            attr = _name(key)
            folded = str(value).lower()
            if attr in {"hidden", "src"} or (attr == "href" and tag != "a"):
                raise SourceCoverageError(f"{path}: unsupported attribute {attr}")
            simple_endnote_link = (
                tag == "div" and attr == "class" and folded.strip() == "endnote-link"
                and len(node) == 1 and _name(node[0].tag) == "a"
                and node[0].attrib.get("href", "").startswith("#")
            )
            if not simple_endnote_link and attr in {"type", "role", "class"} and any(
                term in folded for term in ("footnote", "endnote", "noteref", "pagebreak")
            ):
                raise SourceCoverageError(f"{path}: unsupported annotation {attr}={value!r}")
            if attr == "style" and any(
                term in folded for term in ("display:none", "display: none",
                                             "visibility:hidden", "visibility: hidden")
            ):
                raise SourceCoverageError(f"{path}: hidden content requires explicit handling")
            if attr == "aria-hidden" and folded not in {"true", "false"}:
                raise SourceCoverageError(f"{path}: unsupported aria-hidden value")
        if tag in BLOCKS or tag == "br":
            parts.append(" ")
        if tag in {"p", "li", "dt", "dd", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6"}:
            count += 1
        if node.text:
            parts.append(node.text)
        for child in node:
            visit(child)
            if child.tail:
                parts.append(child.tail)
        if tag in BLOCKS:
            parts.append(" ")

    visit(bodies[0])
    reference = "".join(parts)
    return _tokens(reference), count


def _prose_from_markdown(text: str, *, standalone: bool = False) -> str:
    """Strip generated markup while retaining escaped original punctuation."""
    if standalone:
        text = re.sub(STRIKE_PATTERN, lambda m: "\uf8f1" + m.group()[2:-2] + "\uf8f2", text)
        text = re.sub(ORDINAL_SUP_PATTERN, lambda m: "\uf8f3" + m.group()[1:-1] + "\uf8f4", text)
        text = re.sub(UNDERLINE_PATTERN, lambda m: "\uf8f5" + m.group()[2:-2] + "\uf8f6", text)
    markers = ("*", chr(96), "[", "]", chr(92)) + (("~", "^", "+") if standalone else ())
    protected = {chr(92) + char: chr(0xE000 + index)
                 for index, char in enumerate(markers)}
    for escaped, sentinel in protected.items():
        text = text.replace(escaped, sentinel)
    text = text.replace("*", "").replace(chr(96), "")
    for escaped, sentinel in protected.items():
        text = text.replace(sentinel, escaped[-1])
    return text


def _from_markdown(chapters: Sequence[Any], *, standalone: bool = False) -> list[str]:
    parts: list[str] = []
    for chapter in chapters:
        text = re.sub(r"(?m)^[ \t]*#{1,6}[ \t]+", "", chapter.content)
        text = text.replace("<!-- bt-scene-break -->", " \uf8ff ")
        text = re.sub(r"(?m)^[ \t]*-[ \t]+", "", text)
        text = LINK_RE.sub(lambda match: match.group(1), text)
        text = re.sub(r"(?m)^<!-- bt-anchor:[A-Za-z_][A-Za-z0-9_.:-]* -->\s*\n?", "", text)
        parts.append(_prose_from_markdown(text, standalone=standalone))
    return _tokens(" ".join(parts))


def audit_standalone_html(text: str, path: str, chapters: Sequence[Any]) -> None:
    """Check the full standalone HTML prose/link inventory, including AO3 notes.

    A separate event consumer inventories the document without using the
    extraction parser's block buffers or chapter boundaries. HTML (unlike EPUB
    XHTML) may have optional end tags; the source is never rewritten.
    """
    from html.parser import HTMLParser
    from collections import Counter

    class Inventory(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.in_body = False
            self.body_count = 0
            self.parts = []
            self.links = []
            self.allowed = ALLOWED_BODY | {"nav", "s", "img", "sup", "u", "ol"}
            self.ordinal_sup = None
            self.underline = None
            self.ordered_list = None
            self.ordered_item = False

        def handle_starttag(self, tag, attrs):
            if tag == "body":
                self.body_count += 1
                self.in_body = True
            if not self.in_body:
                return
            if self.ordinal_sup is not None or self.underline is not None:
                raise SourceCoverageError(f"{path}: nested superscript or underline markup")
            if tag not in self.allowed:
                raise SourceCoverageError(f"{path}: unsupported standalone HTML element <{tag}>")
            if tag == "ol":
                if attrs or self.ordered_list is not None:
                    raise SourceCoverageError(f"{path}: unsupported ordered list nesting or attributes")
                self.ordered_list = 0
                self.parts.append(" ")
                return
            if self.ordered_list is not None:
                if tag == "li":
                    if attrs or self.ordered_item:
                        raise SourceCoverageError(f"{path}: unsupported ordered item nesting or attributes")
                    self.ordered_list += 1
                    self.ordered_item = True
                    self.parts.append(f" {self.ordered_list}. ")
                    return
                if (not self.ordered_item or tag in BLOCKS
                        or tag in {"ul", "br", "hr"}):
                    raise SourceCoverageError(f"{path}: unsupported ordered list structure")
            if tag == "u":
                if attrs:
                    raise SourceCoverageError(f"{path}: unsupported underline attributes")
                self.underline = []
                return
            if tag == "sup":
                if attrs:
                    raise SourceCoverageError(f"{path}: unsupported ordinal superscript attributes")
                self.ordinal_sup = []
                return
            attributes = dict(attrs)
            if tag == "img":
                reference = standalone_image_reference(attributes)
                if reference is not None:
                    label, href = reference
                    self.parts.append(label)
                    self.links.append(href)
                return
            if "hidden" in attributes or "src" in attributes:
                raise SourceCoverageError(f"{path}: unsupported hidden or embedded HTML content")
            style = (attributes.get("style") or "").lower()
            if re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", style):
                raise SourceCoverageError(f"{path}: hidden HTML content requires explicit handling")
            if tag == "s":
                self.parts.append("\uf8f1")
            if tag in BLOCKS or tag == "br":
                self.parts.append(" ")
            if tag == "hr":
                self.parts.append(" \uf8ff ")
            if tag == "a" and attributes.get("href"):
                self.links.append(_canonical_href(attributes["href"], path))

        def handle_endtag(self, tag):
            if self.in_body and self.ordinal_sup is not None:
                suffix = "".join(self.ordinal_sup)
                if tag != "sup" or suffix not in {"st", "nd", "rd", "th"}:
                    raise SourceCoverageError(f"{path}: unsupported ordinal superscript")
                self.parts.append("\uf8f3" + suffix + "\uf8f4")
                self.ordinal_sup = None
                return
            if self.in_body and tag == "sup":
                raise SourceCoverageError(f"{path}: unbalanced ordinal superscript")
            if self.in_body and self.underline is not None:
                value = "".join(self.underline)
                if tag != "u" or not value or value != value.strip() or "\n" in value or "\r" in value:
                    raise SourceCoverageError(f"{path}: unsupported underline")
                self.parts.append("\uf8f5" + value + "\uf8f6")
                self.underline = None
                return
            if self.in_body and tag == "u":
                raise SourceCoverageError(f"{path}: unbalanced underline")
            if self.in_body and tag == "li" and self.ordered_list is not None:
                if not self.ordered_item:
                    raise SourceCoverageError(f"{path}: unbalanced ordered item")
                self.ordered_item = False
                self.parts.append(" ")
                return
            if self.in_body and tag == "ol":
                if self.ordered_list is None or self.ordered_item or not self.ordered_list:
                    raise SourceCoverageError(f"{path}: unbalanced ordered list")
                self.ordered_list = None
                self.parts.append(" ")
                return
            if self.in_body and tag == "s":
                self.parts.append("\uf8f2")
            if self.in_body and tag in BLOCKS:
                self.parts.append(" ")
            if tag == "body":
                self.in_body = False

        def handle_data(self, data):
            if self.in_body:
                if self.ordinal_sup is not None:
                    self.ordinal_sup.append(data)
                elif self.underline is not None:
                    self.underline.append(data)
                elif self.ordered_list is not None and not self.ordered_item:
                    if data.strip():
                        raise SourceCoverageError(f"{path}: text outside ordered item")
                else:
                    self.parts.append(data)

    inventory = Inventory()
    inventory.feed(text)
    inventory.close()
    if (inventory.body_count != 1 or inventory.in_body or inventory.ordinal_sup is not None
            or inventory.underline is not None or inventory.ordered_list is not None):
        raise SourceCoverageError(f"{path}: expected exactly one complete HTML body")
    expected = _tokens("".join(inventory.parts))
    actual = _from_markdown(chapters, standalone=True)
    if expected != actual:
        raise SourceCoverageError(f"{path}: standalone HTML text coverage mismatch")
    actual_links = [match.group(2) for chapter in chapters
                    for match in LINK_RE.finditer(chapter.content)]
    if Counter(inventory.links) != Counter(actual_links):
        raise SourceCoverageError(f"{path}: standalone HTML link coverage mismatch")


def _navigation_is_exclusive(raw: bytes, path: str) -> None:
    """Navigation XHTML is excludable only if body has no non-navigation prose."""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SourceCoverageError(f"{path}: invalid navigation XHTML: {exc}") from exc
    bodies = [node for node in root.iter() if _name(node.tag) == "body"]
    if len(bodies) != 1:
        raise SourceCoverageError(f"{path}: navigation XHTML must have one body")
    outer: list[str] = []
    navigation_count = 0

    def visit(node: ET.Element) -> None:
        nonlocal navigation_count
        if _name(node.tag) == "nav":
            navigation_count += 1
            return
        if node.text:
            outer.append(node.text)
        for child in node:
            visit(child)
            if child.tail:
                outer.append(child.tail)

    visit(bodies[0])
    if not navigation_count or _tokens(" ".join(outer)):
        raise SourceCoverageError(
            f"{path}: navigation document contains text outside its nav elements "
            "or has no nav; cannot exclude it from coverage"
        )


def _archive_path(opf_path: str, href: str) -> str:
    decoded = unquote(href.split("#", 1)[0].split("?", 1)[0])
    if not decoded or decoded.startswith("/") or "\\" in decoded:
        raise SourceCoverageError(f"Unsafe EPUB href {href!r}")
    result = posixpath.normpath(posixpath.join(posixpath.dirname(opf_path), decoded))
    if result in {".", ".."} or result.startswith("../"):
        raise SourceCoverageError(f"EPUB href escapes archive: {href!r}")
    return result


def _verify_toc(root: ET.Element, path: str, archive: zipfile.ZipFile,
                spine_paths: set[str]) -> set[str]:
    """An in-spine TOC is regenerable only with resolvable, unambiguous entries."""
    navs = [node for node in root.iter() if _name(node.tag) == "nav"]
    if not navs:
        return set()
    if len(navs) != 1:
        raise SourceCoverageError(f"{path}: multiple navigation regions unsupported")
    nav = navs[0]
    if not any(_name(key) == "type" and value == "toc"
               for key, value in nav.attrib.items()):
        raise SourceCoverageError(f"{path}: only an explicit epub:type=toc nav is supported")
    allowed = {"nav", "ol", "li", "a", "span", "em", "i", "strong", "b"}
    for node in nav.iter():
        if _name(node.tag) not in allowed:
            raise SourceCoverageError(f"{path}: unsupported TOC element <{_name(node.tag)}>")
        if _name(node.tag) not in {"a", "span", "em", "i", "strong", "b"} and (
            (node.text or "").strip() or (node.tail or "").strip()
        ):
            raise SourceCoverageError(f"{path}: prose inside TOC outside link label")
    entries = [node for node in nav.iter() if _name(node.tag) == "li"]
    if not entries:
        raise SourceCoverageError(f"{path}: empty TOC")
    targets: set[str] = set()
    for li in entries:
        anchors = [node for node in li.iter() if _name(node.tag) == "a"]
        if len(anchors) != 1 or not "".join(anchors[0].itertext()).strip():
            raise SourceCoverageError(f"{path}: ambiguous TOC entry")
        href = anchors[0].attrib.get("href", "")
        if not href or "?" in href or "#" not in href:
            raise SourceCoverageError(f"{path}: TOC link requires a relative document fragment")
        target, fragment = href.split("#", 1)
        if not target or not fragment:
            raise SourceCoverageError(f"{path}: empty TOC target or fragment")
        target_path = _archive_path(path, target)
        if target_path not in spine_paths or target_path in targets:
            raise SourceCoverageError(f"{path}: missing or repeated TOC spine target {target_path}")
        try:
            document = ET.fromstring(archive.read(target_path))
        except (KeyError, ET.ParseError) as exc:
            raise SourceCoverageError(f"{path}: broken TOC target {target_path}") from exc
        if not any(node.attrib.get("id") == unquote(fragment) for node in document.iter()):
            raise SourceCoverageError(f"{path}: broken TOC fragment {fragment}")
        targets.add(target_path)
    return targets


def _verify_svg_cover(root: ET.Element, path: str, archive: zipfile.ZipFile,
                      media_by_path: Mapping[str, str]) -> dict[str, str] | None:
    """Accept only a transparent, image-only SVG cover wrapper; seal raster bytes."""
    svgs = [node for node in root.iter() if _name(node.tag) == "svg"]
    if not svgs:
        return None
    if len(svgs) != 1:
        raise SourceCoverageError(f"{path}: multiple SVG regions unsupported")
    svg = svgs[0]
    children = list(svg)
    if len(children) != 1 or _name(children[0].tag) != "image" or (
        "".join(svg.itertext()).strip()
    ):
        raise SourceCoverageError(f"{path}: SVG cover must contain exactly one image and no prose")
    image = children[0]
    if list(image):
        raise SourceCoverageError(f"{path}: nested image markup unsupported")
    if any(_name(key).startswith("on") for node in (svg, image) for key in node.attrib):
        raise SourceCoverageError(f"{path}: executable SVG attributes unsupported")
    hrefs = [v for k, v in image.attrib.items() if _name(k) == "href"]
    if len(hrefs) != 1:
        raise SourceCoverageError(f"{path}: SVG image must have one href")
    image_path = _archive_path(path, hrefs[0])
    media_type = media_by_path.get(image_path)
    if media_type not in {"image/jpeg", "image/png", "image/gif"}:
        raise SourceCoverageError(f"{path}: cover image not declared as supported raster artwork")
    try:
        data = archive.read(image_path)
    except KeyError as exc:
        raise SourceCoverageError(f"{path}: missing embedded cover {image_path}") from exc
    if not data:
        raise SourceCoverageError(f"{path}: empty embedded cover")
    return {"path": image_path, "media_type": media_type, "sha256": _sha(data)}


def audit_epub(
    source: Path,
    chapters: Sequence[Any],
    *,
    extract_document: Callable[[str, str], Sequence[Any]],
    decode_text: Callable[[bytes, str], str],
) -> dict[str, Any]:
    """Certify all linear spine text and reject substantive off-spine XHTML."""
    if not source.is_file() or not zipfile.is_zipfile(source):
        raise SourceCoverageError("Original EPUB is not a valid ZIP archive")
    source_bytes = source.read_bytes()
    with zipfile.ZipFile(source) as archive:
        members = archive.namelist()
        if len(members) != len(set(members)):
            raise SourceCoverageError("EPUB ZIP has duplicate archive paths")
        try:
            container = ET.fromstring(archive.read("META-INF/container.xml"))
            opf_path = next(
                (n.attrib.get("full-path") for n in container.iter()
                 if _name(n.tag) == "rootfile"), None
            )
            if not opf_path or opf_path.startswith("/") or ".." in Path(opf_path).parts:
                raise SourceCoverageError("EPUB container has no safe package path")
            opf = ET.fromstring(archive.read(opf_path))
        except (KeyError, ET.ParseError) as exc:
            raise SourceCoverageError(f"Invalid EPUB package: {exc}") from exc

        manifest: dict[str, dict[str, str]] = {}
        for node in opf.iter():
            if _name(node.tag) != "item":
                continue
            item_id, href = node.attrib.get("id"), node.attrib.get("href")
            if not item_id or not href or item_id in manifest:
                raise SourceCoverageError("Missing or duplicate EPUB manifest item")
            manifest[item_id] = {
                "path": _archive_path(opf_path, href),
                "media": node.attrib.get("media-type", ""),
                "properties": node.attrib.get("properties", ""),
            }
        spine = [node.attrib["idref"] for node in opf.iter()
                 if _name(node.tag) == "itemref" and node.attrib.get("idref")]
        if not spine or len(spine) != len(set(spine)):
            raise SourceCoverageError("Empty or duplicated EPUB spine")

        spine_paths = {manifest[i]["path"] for i in spine if i in manifest}
        media_by_path = {item["path"]: item["media"] for item in manifest.values()}
        covered: set[str] = set()
        reproduced: list[Any] = []
        documents: list[dict[str, Any]] = []
        for item_id in spine:
            item = manifest.get(item_id)
            if item is None:
                raise SourceCoverageError(f"Unknown EPUB spine idref {item_id}")
            path = item["path"]
            if path in covered:
                raise SourceCoverageError(f"Duplicate spine document {path}")
            covered.add(path)
            if "nav" in item["properties"].split():
                try:
                    _navigation_is_exclusive(archive.read(path), path)
                except KeyError as exc:
                    raise SourceCoverageError(f"Missing navigation XHTML {path}") from exc
                documents.append({"path": path, "state": "excluded_navigation"})
                continue
            if item["media"] not in TEXT_MEDIA:
                raise SourceCoverageError(f"Unsupported EPUB spine media {item['media']!r}: {path}")
            try:
                raw = archive.read(path)
            except KeyError as exc:
                raise SourceCoverageError(f"Missing spine document {path}") from exc
            try:
                xml_root = ET.fromstring(raw)
            except ET.ParseError as exc:
                raise SourceCoverageError(f"{path}: invalid XHTML: {exc}") from exc
            toc_targets = _verify_toc(xml_root, path, archive, spine_paths)
            cover_image = _verify_svg_cover(xml_root, path, archive, media_by_path)
            reference, blocks = _reference(
                raw, path, allow_toc=bool(toc_targets), allow_svg=cover_image is not None
            )
            text = decode_text(raw, path)
            fallback = Path(path).stem.replace("_", " ").replace("-", " ").strip() or item_id
            if "document_path" in inspect.signature(extract_document).parameters:
                generated = list(extract_document(text, fallback, document_path=path))
            else:
                generated = list(extract_document(text, fallback))
            extracted = _from_markdown(generated)
            toc_ids = {
                id(node) for nav in xml_root.iter() if _name(nav.tag) == "nav"
                for node in nav.iter()
            }
            original_links = [
                (_canonical_href(node.attrib["href"], path), _tokens("".join(node.itertext())))
                for node in xml_root.iter()
                if id(node) not in toc_ids and _name(node.tag) == "a"
                and node.attrib.get("href")
            ]
            markdown_links = [
                (match.group(2), _tokens(_prose_from_markdown(match.group(1))))
                for chapter in generated
                for match in LINK_RE.finditer(chapter.content)
            ]
            if original_links != markdown_links:
                raise SourceCoverageError(f"{path}: link text or destination lost or changed")
            # A source link must land inside its exact generated unit. Otherwise
            # a split XHTML document could silently create a broken output link.
            for chapter in generated:
                for link in LINK_RE.finditer(chapter.content):
                    href = link.group(2)
                    if href.startswith("#"):
                        marker = f"<!-- bt-anchor:{href[1:]} -->"
                        if chapter.content.count(marker) != 1:
                            raise SourceCoverageError(
                                f"{path}: local fragment link lost its in-unit target {href!r}"
                            )
            if reference != extracted:
                first = next((i for i, pair in enumerate(zip(reference, extracted))
                              if pair[0] != pair[1]), min(len(reference), len(extracted)))
                raise SourceCoverageError(
                    f"{path}: missing, changed or reordered text at token {first + 1} "
                    f"(original={len(reference)}, extracted={len(extracted)})"
                )
            if not reference:
                raise SourceCoverageError(f"{path}: no readable text in spine body")
            reproduced.extend(generated)
            documents.append({
                "path": path, "state": "verified", "xhtml_sha256": _sha(raw),
                "reference_sha256": _sha("\n".join(reference).encode("utf-8")),
                "text_tokens": len(reference), "text_blocks": blocks,
                "chapter_count": len(generated),
                **({"cover_image": cover_image} if cover_image is not None else {}),
                **({"toc_targets": len(toc_targets)} if toc_targets else {}),
            })

        for item in manifest.values():
            if item["media"] not in TEXT_MEDIA or item["path"] in covered:
                continue
            if "nav" in item["properties"].split():
                try:
                    _navigation_is_exclusive(archive.read(item["path"]), item["path"])
                except KeyError as exc:
                    raise SourceCoverageError(f"Missing off-spine navigation XHTML {item['path']}") from exc
                documents.append({"path": item["path"], "state": "excluded_navigation"})
                continue
            try:
                reference, _ = _reference(archive.read(item["path"]), item["path"])
            except KeyError as exc:
                raise SourceCoverageError(f"Missing off-spine XHTML {item['path']}") from exc
            if reference:
                raise SourceCoverageError(
                    f"{item['path']}: {len(reference)} text tokens outside EPUB spine"
                )
            documents.append({"path": item["path"], "state": "excluded_empty"})

        declared = {item["path"] for item in manifest.values()}
        for member in archive.namelist():
            if member.lower().endswith((".xhtml", ".html", ".htm")) and member not in declared:
                raise SourceCoverageError(
                    f"{member}: XHTML document exists outside the EPUB manifest"
                )

    if len(reproduced) != len(chapters) or any(
        left.title != right.title or left.content != right.content
        for left, right in zip(reproduced, chapters)
    ):
        raise SourceCoverageError("Audited chapter list differs from extracted chapter order/content")
    return {
        "schema_version": 1, "validator": VALIDATOR, "state": "verified",
        "source_sha256": _sha(source_bytes), "source_size_bytes": len(source_bytes),
        "chapter_count": len(chapters), "documents": documents,
        "extracted": [
            {"number": n, "sha256": _sha(chapter.content.encode("utf-8"))}
            for n, chapter in enumerate(chapters, 1)
        ],
    }


def coverage_integrity_errors(
    book_dir: Path,
    metadata: Mapping[str, Any],
    progress: Mapping[str, Any],
    *,
    verified_extracted_sha256: Mapping[str, str] | None = None,
) -> list[str]:
    """Verify EPUB coverage, optionally reusing same-preflight verified corpus hashes."""
    if metadata.get("source_format") != "epub":
        return []
    path = book_dir / COVERAGE_PATH
    if not path.is_file():
        return ["Missing EPUB source-coverage.json; certify the exact original EPUB before translation"]
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        return [f"Invalid source-coverage.json: {exc}"]
    if not isinstance(report, dict):
        return ["Invalid source-coverage.json object"]
    errors: list[str] = []
    from .epub_preserve import (VALIDATOR as PRESERVE_VALIDATOR, MODE as PRESERVE_MODE,
                                safe_external_image_reference)
    expected_validator = PRESERVE_VALIDATOR if metadata.get("layout_mode") == PRESERVE_MODE else VALIDATOR
    if (report.get("schema_version"), report.get("validator"), report.get("state")) != (
        1, expected_validator, "verified"
    ):
        errors.append("Invalid EPUB source-coverage validator/version/state")
    source = metadata.get("source")
    if not isinstance(source, Mapping):
        errors.append("Missing source identity for EPUB coverage")
    elif report.get("source_sha256") != source.get("sha256") or report.get("source_size_bytes") != source.get("size_bytes"):
        errors.append("EPUB source-coverage identity disagrees with metadata")
    chapters, recorded = progress.get("chapters"), report.get("extracted")
    if not isinstance(chapters, list) or not isinstance(recorded, list):
        return errors + ["Malformed source-coverage chapter records"]
    if report.get("chapter_count") != len(chapters) or len(recorded) != len(chapters):
        return errors + ["EPUB source-coverage chapter count mismatch"]
    docs = report.get("documents")
    if not isinstance(docs, list) or not docs:
        errors.append("EPUB source-coverage has no documents")
    else:
        paths: set[str] = set()
        covered_count = 0
        for doc in docs:
            if not isinstance(doc, Mapping):
                errors.append("Invalid EPUB source-coverage document entry")
                continue
            path = doc.get("path")
            if not isinstance(path, str) or not path or path in paths:
                errors.append("Duplicate or invalid EPUB coverage document path")
                continue
            paths.add(path)
            state = doc.get("state")
            if expected_validator == PRESERVE_VALIDATOR:
                images = doc.get("images")
                if not isinstance(images, list):
                    errors.append(f"Missing preserved image inventory for {path}")
                else:
                    for asset in images:
                        if isinstance(asset, Mapping) and asset.get("kind") == "external-image-reference":
                            url = asset.get("url")
                            if (set(asset) != {"kind", "url", "reference_sha256", "availability"}
                                    or not safe_external_image_reference(url)
                                    or asset.get("availability") != "unverified"
                                    or asset.get("reference_sha256") != hashlib.sha256(url.encode("utf-8")).hexdigest()):
                                errors.append(f"Invalid external image reference for {path}")
                            continue
                        if (not isinstance(asset, Mapping)
                                or not isinstance(asset.get("path"), str)
                                or not asset["path"] or asset["path"].startswith("/")
                                or ".." in Path(asset["path"]).parts
                                or not isinstance(asset.get("sha256"), str)
                                or not SHA_RE.fullmatch(asset["sha256"])
                                or asset.get("media_type") not in {"image/jpeg", "image/png", "image/gif", "image/svg+xml"}):
                            errors.append(f"Invalid preserved image identity for {path}")
            if state == "verified":
                covered_count += 1
                if (expected_validator == PRESERVE_VALIDATOR and (
                        type(doc.get("text_tokens")) is not int or doc["text_tokens"] < 1
                        or type(doc.get("text_blocks")) is not int or doc["text_blocks"] < 1)):
                    errors.append(f"Invalid preserved paragraph inventory for {path}")
                if (not isinstance(doc.get("xhtml_sha256"), str)
                        or not SHA_RE.fullmatch(doc["xhtml_sha256"])
                        or (expected_validator != PRESERVE_VALIDATOR and (
                            not isinstance(doc.get("reference_sha256"), str) or not SHA_RE.fullmatch(doc["reference_sha256"])))
                        or type(doc.get("text_tokens")) is not int or doc["text_tokens"] < 1
                        or type(doc.get("text_blocks")) is not int or doc["text_blocks"] < 0
                        or type(doc.get("chapter_count")) is not int or doc["chapter_count"] < 1):
                    errors.append(f"Invalid coverage inventory for {path}")
            elif state in {"preserved_artwork", "preserved_toc"} and expected_validator == PRESERVE_VALIDATOR:
                if not isinstance(doc.get("xhtml_sha256"), str) or not SHA_RE.fullmatch(doc["xhtml_sha256"]):
                    errors.append(f"Invalid preserved XHTML SHA-256 for {path}")
            elif state not in {"excluded_navigation", "excluded_empty"}:
                errors.append(f"Unsupported EPUB coverage state for {path}")
        if covered_count == 0:
            errors.append("EPUB source-coverage lacks verified spine documents")
        if sum(
            d.get("chapter_count", 0) for d in docs
            if isinstance(d, Mapping) and d.get("state") == "verified"
            and type(d.get("chapter_count")) is int
        ) != len(chapters):
            errors.append("EPUB coverage document chapter totals disagree with progress")
    cover_documents = [
        d["cover_image"] for d in docs
        if isinstance(d, Mapping) and isinstance(d.get("cover_image"), Mapping)
    ] if isinstance(docs, list) else []
    if len(cover_documents) > 1:
        errors.append("Multiple embedded raster covers require explicit handling")
    if cover_documents:
        cover = cover_documents[0]
        cover_path = metadata.get("cover_path")
        if (not isinstance(cover_path, str)
                or Path(cover_path).is_absolute()
                or Path(cover_path).parts[:1] != ("source",)
                or ".." in Path(cover_path).parts):
            errors.append("Certified cover asset is missing or has an unsafe path")
        elif (cover.get("media_type") not in {"image/jpeg", "image/png", "image/gif"}
              or not isinstance(cover.get("sha256"), str)
              or not SHA_RE.fullmatch(cover["sha256"])):
            errors.append("Invalid cover identity in EPUB coverage")
        else:
            try:
                current_cover = _sha((book_dir / cover_path).read_bytes())
            except OSError:
                errors.append("Certified cover artwork is missing")
            else:
                if current_cover != cover["sha256"]:
                    errors.append("Certified cover artwork fingerprint mismatch")
    for chapter, record in zip(chapters, recorded):
        if not isinstance(chapter, Mapping) or not isinstance(record, Mapping):
            errors.append("Invalid EPUB source-coverage chapter entry")
            continue
        n, rel = chapter.get("number"), chapter.get("source_path")
        sha = record.get("sha256")
        if record.get("number") != n or not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            errors.append(f"Chapter {n}: invalid source-coverage fingerprint")
            continue
        if not isinstance(rel, str) or not Path(rel).parts or Path(rel).parts[0] != "extracted" or Path(rel).is_absolute() or ".." in Path(rel).parts:
            errors.append(f"Chapter {n}: invalid extracted artifact path")
            continue
        if verified_extracted_sha256 is None:
            try:
                actual = _sha((book_dir / rel).read_bytes())
            except OSError:
                errors.append(f"Chapter {n}: extracted source is missing for coverage")
                continue
        else:
            # Only reuse hashes after verifying the full sealed corpus in this call.
            actual = verified_extracted_sha256.get(rel)
            if actual is None:
                errors.append(f"Chapter {n}: no verified corpus fingerprint for coverage")
                continue
        if actual != sha:
            errors.append(f"Chapter {n}: source-coverage fingerprint mismatch")
    return errors
