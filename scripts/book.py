#!/usr/bin/env python3
"""File-based helper for Book Translator.

The helper performs structural work only: source extraction, workspace validation,
and Markdown assembly. It does not call an LLM and does not perform literary review.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from workflow import (
    FilesystemStorage,
    canonical_unit_id,
    RepositoryError,
    ReviewEvidenceError,
    ReviewLedgerManager,
    SchemaError,
    SchemaKind,
    StorageError,
    WorkflowStateRepository,
)
from workflow.claim_cli import ClaimCliError, register_claim_commands
from workflow.editorial_reopen import EditorialReopenError, register_editorial_reopen_command
from workflow.patch_cli import PatchCliError, register_patch_command
from workflow.review_cli import ReviewCliError, register_review_commands
from workflow.reviews import REVIEW_EVIDENCE_VERSION
from workflow.schemas import SCHEMA_VERSION
from workflow.source_updates import historical_extracted_paths
from workflow.source_coverage import (COVERAGE_PATH, SourceCoverageError, audit_epub,
                                      canonical_external_href, audit_standalone_html,
                                      standalone_image_reference)
from workflow.epub_preserve import (needs_preserved_xhtml, extract as preserve_extract,
    audit as preserve_audit, PreservedEpubError, MODE as PRESERVE_MODE)


ALLOWED_STATUSES = {"pending", "extracted", "translated", "reviewed"}
CANONICAL_REPOSITORY = "https://github.com/tim8es/book-translator"
REPO_ROOT = Path(__file__).resolve().parents[1]


class BookError(RuntimeError):
    """Expected workflow error suitable for CLI output."""


@dataclass
class Chapter:
    title: str
    content: str


class BlockHTMLParser(HTMLParser):
    """Extract headings and readable block text from simple HTML/XHTML."""

    BLOCK_TAGS = {"p", "div", "li", "dt", "dd", "blockquote", "pre"}
    HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
    # Navigation is recreated from the verified ordered chapter list.
    # The source-coverage audit independently validates all TOC targets.
    SKIP_TAGS = {"script", "style", "svg", "head"}
    INLINE_MARKERS = {"em": "*", "i": "*", "strong": "**", "b": "**", "code": "`"}
    # The plain-text extractor cannot represent these structures faithfully.
    UNSUPPORTED_SEMANTICS = {"img", "table", "figure", "figcaption", "aside",
                             "sup", "sub", "math", "ruby", "audio", "video"}

    def __init__(self, *, skip_navigation: bool = True, document_path: str | None = None,
                 standalone_strike: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._standalone_html = standalone_strike
        self._inline_markers = self.INLINE_MARKERS | ({"s": "~~"} if standalone_strike else {})
        self._literal_markers = ("*", "`", "[", "]", chr(92)) + (("~", "^", "+") if standalone_strike else ())
        self._ordinal_sup: list[str] | None = None
        self._underline: list[str] | None = None
        self._ordered_list: int | None = None
        self._ordered_item = False
        self._skip_tags = self.SKIP_TAGS | ({"nav"} if skip_navigation else set())
        self._document_name = Path(document_path).name if document_path else None
        self._local_targets: set[str] = set()
        self.blocks: list[tuple[str, str]] = []
        self._tag: str | None = None
        self._parts: list[str] = []
        self._skip_depth = 0
        self._inline_stack: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if self._ordinal_sup is not None:
            raise BookError("Nested markup in standalone HTML ordinal superscript")
        if self._underline is not None:
            raise BookError("Nested markup in standalone HTML underline")
        if tag in self._skip_tags:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if self._standalone_html and tag == "ol":
            if attrs or self._ordered_list is not None:
                raise BookError("Nested or attributed standalone HTML ordered list")
            self._flush()
            self._ordered_list = 0
            return
        if self._ordered_list is not None:
            if tag == "li":
                if self._ordered_item or attrs:
                    raise BookError("Nested or attributed standalone HTML ordered item")
                self._flush()
                self._ordered_list += 1
                self._ordered_item = True
                self._tag = "ordered-li"
                return
            if (not self._ordered_item or tag in self.BLOCK_TAGS
                    or tag in self.HEADING_TAGS or tag in {"ul", "hr", "br"}):
                raise BookError("Unsupported nested structure in standalone HTML ordered list")
        if tag == "u" and self._standalone_html:
            if attrs or any(name == "code" for name, _ in self._inline_stack):
                raise BookError("Unsupported attributes or code in standalone HTML underline")
            self._underline = []
            return
        if tag == "sup" and self._standalone_html:
            if attrs or any(name == "code" for name, _ in self._inline_stack):
                raise BookError("Unsupported attributes or code in standalone HTML ordinal superscript")
            self._ordinal_sup = []
            return
        if tag == "img" and self._standalone_html:
            if len(dict(attrs)) != len(attrs) or self._inline_stack:
                raise BookError("ambiguous standalone HTML image markup")
            try:
                reference = standalone_image_reference(dict(attrs))
            except SourceCoverageError as exc:
                raise BookError(str(exc)) from exc
            if reference is not None:
                label, href = reference
                self._parts.append(f"[{label}]({href})")
            return
        if tag in self.UNSUPPORTED_SEMANTICS:
            raise BookError(f"Unsupported semantic HTML element <{tag}>; extraction would lose structure")
        if tag == "hr":
            self._flush()
            self.blocks.append(("hr", "<!-- bt-scene-break -->"))
            return
        if tag == "a":
            href = dict(attrs).get("href") or ""
            external = canonical_external_href(href) if href else None
            if external is not None:
                href = external
            elif href:
                local = re.fullmatch(
                    r"(?:(?P<file>[A-Za-z0-9_.-]+\.(?:xhtml|html|htm)))?#"
                    r"(?P<fragment>[A-Za-z_][A-Za-z0-9_.:-]*)", href
                )
                if (not local or not self._document_name or
                        (local.group("file") and local.group("file") != self._document_name)):
                    raise BookError("Unsupported anchor destination; only same-document EPUB fragments or safe external links are supported")
                href = "#" + local.group("fragment")
                self._local_targets.add(local.group("fragment"))
            if href:
                self._parts.append("[")
            self._inline_stack.append(("a", href))
            return
        if tag in self._inline_markers:
            if tag == "s" and any(name in {"s", "code"} for name, _ in self._inline_stack):
                raise BookError("Unsupported nested or code strikethrough in standalone HTML")
            marker = self._inline_markers[tag]
            self._parts.append(marker)
            self._inline_stack.append((tag, marker))
            return
        if tag in self.HEADING_TAGS or tag in self.BLOCK_TAGS:
            self._flush()
            anchor_id = dict(attrs).get("id") or ""
            if anchor_id and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]*", anchor_id):
                self.blocks.append(("anchor", f"<!-- bt-anchor:{anchor_id} -->"))
            self._tag = tag
        elif tag == "br":
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._skip_tags and self._skip_depth:
            self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if self._ordinal_sup is not None:
            suffix = "".join(self._ordinal_sup)
            if tag != "sup" or suffix not in {"st", "nd", "rd", "th"}:
                raise BookError("Only plain English ordinal superscript suffixes are supported")
            self._parts.append("^" + suffix + "^")
            self._ordinal_sup = None
            return
        if tag == "sup" and self._standalone_html:
            raise BookError("Unbalanced standalone HTML ordinal superscript")
        if self._underline is not None:
            value = "".join(self._underline)
            if tag != "u" or not value or value != value.strip() or "\n" in value or "\r" in value:
                raise BookError("Only plain nonempty single-line standalone HTML underline is supported")
            self._parts.append("++" + "".join(chr(92) + c if c in self._literal_markers else c for c in value) + "++")
            self._underline = None
            return
        if tag == "u" and self._standalone_html:
            raise BookError("Unbalanced standalone HTML underline")
        if self._standalone_html and tag == "li" and self._ordered_list is not None:
            if not self._ordered_item or not self._parts:
                raise BookError("Unbalanced or empty standalone HTML ordered item")
            self._flush()
            self._ordered_item = False
            return
        if self._standalone_html and tag == "ol":
            if self._ordered_list is None or self._ordered_item or not self._ordered_list:
                raise BookError("Unbalanced or empty standalone HTML ordered list")
            self._ordered_list = None
            return
        if tag == "a":
            if not self._inline_stack or self._inline_stack[-1][0] != "a":
                raise BookError("Unbalanced HTML anchor")
            href = self._inline_stack.pop()[1]
            if href:
                self._parts.append(f"]({href})")
            return
        if tag in self._inline_markers:
            if not self._inline_stack or self._inline_stack[-1][0] != tag:
                raise BookError(f"Unbalanced inline HTML closing tag </{tag}>")
            self._parts.append(self._inline_stack.pop()[1])
            return
        if self._tag == tag:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            if self._ordinal_sup is not None:
                self._ordinal_sup.append(data)
                return
            if self._underline is not None:
                self._underline.append(data)
                return
            if self._ordered_list is not None and not self._ordered_item:
                if data.strip():
                    raise BookError("Text outside standalone HTML ordered item")
                return
            # Literal Markdown markers in source prose are not formatting.
            # Escape them without changing the handling of generated markers.
            self._parts.append("".join(chr(92) + c if c in self._literal_markers else c for c in data))

    def close(self) -> None:
        super().close()
        if self._ordinal_sup is not None:
            raise BookError("Unclosed standalone HTML ordinal superscript")
        if self._underline is not None or self._ordered_list is not None:
            raise BookError("Unclosed standalone HTML underline or ordered list")
        self._flush()

    def _flush(self) -> None:
        if self._inline_stack:
            raise BookError("Unclosed inline HTML formatting at block boundary")
        if not self._parts:
            self._tag = None
            return
        text = re.sub(r"[ \t\r\f\v]+", " ", "".join(self._parts))
        text = re.sub(r"\n\s*\n+", "\n", text).strip()
        if self._tag == "ordered-li":
            if not text:
                raise BookError("Empty standalone HTML ordered item")
            self.blocks.append(("ordered-li", f"{self._ordered_list}. {text}"))
        elif text:
            self.blocks.append((self._tag or "text", text))
        self._parts = []
        self._tag = None


def repo_root() -> Path:
    return REPO_ROOT


def slugify(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^\w\s-]", "", value, flags=re.UNICODE)
    value = re.sub(r"[\s_]+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    return value or "book"


def decode_text(data: bytes, source: str) -> str:
    for encoding in ("utf-8-sig", "utf-16", "cp1251", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise BookError(f"Cannot decode text from {source}; convert it to UTF-8 first.")


def detect_format(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".epub":
        if not zipfile.is_zipfile(path):
            raise BookError(f"{path} has .epub extension but is not a ZIP-based EPUB.")
        with zipfile.ZipFile(path) as zf:
            if "META-INF/container.xml" not in set(zf.namelist()):
                raise BookError(f"{path} does not contain META-INF/container.xml.")
        return "epub"
    if suffix in {".html", ".htm"}:
        return "html"
    if suffix == ".xhtml":
        return "xhtml"
    if suffix == ".txt":
        return "txt"
    if suffix in {".md", ".markdown"}:
        return "markdown"
    if suffix == ".docx":
        raise BookError("DOCX automatic extraction is not implemented by this helper; use an agent capable of reading DOCX.")
    if suffix == ".pdf":
        raise BookError("PDF automatic extraction is not implemented by this helper; use an agent capable of reliable PDF extraction.")
    raise BookError(f"Unsupported source format: {suffix or '<no extension>'}")


def html_blocks(
    text: str, *, skip_navigation: bool = True, document_path: str | None = None,
    standalone_strike: bool = False,
) -> list[tuple[str, str]]:
    parser = BlockHTMLParser(skip_navigation=skip_navigation, document_path=document_path,
                             standalone_strike=standalone_strike)
    parser.feed(text)
    parser.close()
    # Only anchors needed by local links become explicit, non-prose markers.
    return [
        (tag, value) for tag, value in parser.blocks
        if tag != "anchor" or value[len("<!-- bt-anchor:"):-len(" -->")] in parser._local_targets
    ]


def blocks_to_markdown(blocks: Iterable[tuple[str, str]]) -> str:
    lines: list[str] = []
    previous_tag = None
    for tag, text in blocks:
        if tag == "ordered-li":
            if previous_tag == "ordered-li" and not text.startswith("1. "):
                lines[-1] += "\n" + text
            else:
                lines.append(text)
        elif tag in BlockHTMLParser.HEADING_TAGS:
            lines.append(f"{'#' * int(tag[1])} {text}")
        elif tag == "li":
            lines.append(f"- {text}")
        else:
            lines.append(text)
        previous_tag = tag
    return "\n\n".join(lines).strip() + "\n"


def split_html_document(
    text: str, fallback_title: str, *, skip_navigation: bool = True,
    document_path: str | None = None, standalone_strike: bool = False,
) -> list[Chapter]:
    blocks = html_blocks(text, skip_navigation=skip_navigation, document_path=document_path,
                         standalone_strike=standalone_strike)
    if not blocks:
        raise BookError(f"No readable text found in {fallback_title}.")

    split_level = next(
        (
            level
            for level in ("h1", "h2")
            if sum(1 for tag, _ in blocks if tag == level) >= 2
        ),
        None,
    )
    if split_level is None:
        title = next((value for tag, value in blocks if tag in BlockHTMLParser.HEADING_TAGS), fallback_title)
        return [Chapter(title=title, content=blocks_to_markdown(blocks))]

    chapters: list[Chapter] = []
    current: list[tuple[str, str]] = []
    current_title = fallback_title
    for tag, value in blocks:
        if tag == split_level:
            if current:
                chapters.append(Chapter(current_title, blocks_to_markdown(current)))
                current = []
            current_title = value
        current.append((tag, value))
    if current:
        chapters.append(Chapter(current_title, blocks_to_markdown(current)))
    return [chapter for chapter in chapters if chapter.content.strip()]


def split_markdown(text: str, fallback_title: str) -> list[Chapter]:
    lines = text.splitlines()
    headings: list[tuple[int, int, str]] = []
    for index, line in enumerate(lines):
        match = re.match(r"^(#{1,2})\s+(.+?)\s*$", line)
        if match:
            headings.append((index, len(match.group(1)), match.group(2).strip()))

    split_level = next(
        (level for level in (1, 2) if sum(1 for _, found, _ in headings if found == level) >= 2),
        None,
    )
    if split_level is None:
        return [Chapter(fallback_title, text.strip() + "\n")]

    starts = [(index, title) for index, level, title in headings if level == split_level]
    chapters: list[Chapter] = []
    preamble = "\n".join(lines[:starts[0][0]]).strip()
    if preamble:
        chapters.append(Chapter(f"{fallback_title} — front matter", preamble + "\n"))
    for item_index, (start, title) in enumerate(starts):
        end = starts[item_index + 1][0] if item_index + 1 < len(starts) else len(lines)
        content = "\n".join(lines[start:end]).strip()
        if content:
            chapters.append(Chapter(title, content + "\n"))
    return chapters


TXT_CHAPTER_RE = re.compile(
    r"^\s*(?:(?:chapter|глава)\s+(?:\d+|[ivxlcdm]+)|(?:часть|part)\s+(?:\d+|[ivxlcdm]+))\b.*$",
    flags=re.IGNORECASE,
)


def split_txt(text: str, fallback_title: str) -> list[Chapter]:
    lines = text.splitlines()
    starts = [(index, line.strip()) for index, line in enumerate(lines) if TXT_CHAPTER_RE.match(line)]
    if len(starts) < 2:
        return [Chapter(fallback_title, text.strip() + "\n")]

    chapters: list[Chapter] = []
    preamble = "\n".join(lines[:starts[0][0]]).strip()
    if preamble:
        chapters.append(Chapter(f"{fallback_title} — front matter", preamble + "\n"))
    for item_index, (start, title) in enumerate(starts):
        end = starts[item_index + 1][0] if item_index + 1 < len(starts) else len(lines)
        content = "\n".join(lines[start:end]).strip()
        if content:
            chapters.append(Chapter(title, content + "\n"))
    return chapters


def read_epub(source: Path) -> tuple[list[Chapter], dict[str, str | None]]:
    if needs_preserved_xhtml(source):
        try:
            with zipfile.ZipFile(source) as zf:
                opf = ET.fromstring(zf.read(next(n.get("full-path") for n in ET.fromstring(zf.read("META-INF/container.xml")).iter() if n.tag.endswith("rootfile"))))
                def lookup(name):
                    return next((n.text.strip() for n in opf.iter() if n.tag.endswith(name) and n.text and n.text.strip()), None)
                identity = {"title": lookup("title"), "author": lookup("creator"), "source_language": lookup("language")}
            return preserve_extract(source, Chapter), identity
        except PreservedEpubError as exc:
            raise BookError(f"EPUB source-preserving extraction blocked: {exc}") from exc
    with zipfile.ZipFile(source) as zf:
        try:
            container = ET.fromstring(zf.read("META-INF/container.xml"))
        except (KeyError, ET.ParseError) as exc:
            raise BookError(f"Invalid EPUB container: {exc}") from exc

        rootfile = next(
            (node.attrib.get("full-path") for node in container.iter() if node.tag.endswith("rootfile")),
            None,
        )
        if not rootfile:
            raise BookError("EPUB container.xml has no rootfile.")

        try:
            opf = ET.fromstring(zf.read(rootfile))
        except (KeyError, ET.ParseError) as exc:
            raise BookError(f"Invalid EPUB package document: {exc}") from exc

        def metadata_text(local_name: str) -> str | None:
            for node in opf.iter():
                if node.tag.endswith(local_name) and node.text and node.text.strip():
                    return node.text.strip()
            return None

        metadata = {
            "title": metadata_text("title"),
            "author": metadata_text("creator"),
            "source_language": metadata_text("language"),
        }

        manifest: dict[str, tuple[str, str, str]] = {}
        for node in opf.iter():
            if not node.tag.endswith("item"):
                continue
            item_id = node.attrib.get("id")
            href = node.attrib.get("href")
            if item_id and href:
                manifest[item_id] = (
                    href,
                    node.attrib.get("media-type", ""),
                    node.attrib.get("properties", ""),
                )

        spine_ids = [
            node.attrib["idref"]
            for node in opf.iter()
            if node.tag.endswith("itemref") and node.attrib.get("idref")
        ]
        opf_dir = Path(rootfile).parent

        chapters: list[Chapter] = []
        for idref in spine_ids:
            item = manifest.get(idref)
            if not item:
                raise BookError(f"EPUB spine references unknown manifest item: {idref}")
            href, media_type, properties = item
            if "nav" in properties.split():
                continue
            if media_type not in {"application/xhtml+xml", "text/html"}:
                raise BookError(f"Unsupported EPUB spine media type {media_type!r}: {idref}")
            epub_path = (opf_dir / unquote(href.split("#", 1)[0])).as_posix()
            try:
                raw = zf.read(epub_path)
            except KeyError as exc:
                raise BookError(f"EPUB spine references missing file: {epub_path}") from exc
            text = decode_text(raw, epub_path)
            fallback = Path(epub_path).stem.replace("_", " ").replace("-", " ").strip() or idref
            try:
                chapters.extend(split_html_document(text, fallback, document_path=epub_path))
            except BookError as exc:
                raise BookError(f"Cannot extract EPUB spine document {epub_path}: {exc}") from exc

        if not chapters:
            raise BookError("No readable XHTML/HTML chapters found in EPUB spine.")
        return chapters, metadata


def extract_chapters(source: Path, source_format: str) -> tuple[list[Chapter], dict[str, str | None]]:
    if source_format == "epub":
        return read_epub(source)

    text = decode_text(source.read_bytes(), str(source))
    fallback = source.stem.replace("_", " ").replace("-", " ").strip() or "Book"
    if source_format in {"html", "xhtml"}:
        # Standalone HTML navigation may be substantive and is not EPUB-certified.
        # Unlike an EPUB spine item, the original document may span many output
        # units. Resolve its fragment links against the complete document.
        chapters = split_html_document(text, fallback, skip_navigation=False,
                                       document_path=source.name, standalone_strike=True)
        anchors: dict[str, int] = {}
        targets: set[str] = set()
        for chapter in chapters:
            for marker in re.findall(r"(?m)^<!-- bt-anchor:([A-Za-z_][A-Za-z0-9_.:-]*) -->$", chapter.content):
                anchors[marker] = anchors.get(marker, 0) + 1
            targets.update(re.findall(r"(?<!\\)\[[^\[\]\n]+\]\(#([A-Za-z_][A-Za-z0-9_.:-]*)\)", chapter.content))
        if any(anchors.get(target) != 1 for target in targets):
            raise BookError("Standalone HTML has a missing or duplicate local fragment target")
        # Full documents are audited; preserve the historical manual fragment
        # extractor for callers that supply only a snippet rather than a book.
        if re.search(r"<html\b", text, re.IGNORECASE):
            try:
                audit_standalone_html(text, source.name, chapters)
            except SourceCoverageError as exc:
                raise BookError(f"HTML source coverage blocked: {exc}") from exc
        return chapters, {}
    if source_format == "markdown":
        return split_markdown(text, fallback), {}
    if source_format == "txt":
        return split_txt(text, fallback), {}
    raise BookError(f"Extractor not implemented for {source_format}.")


def book_dir_for(slug: str) -> Path:
    return repo_root() / "books" / slug


def state_repository(book_dir: Path) -> WorkflowStateRepository:
    return WorkflowStateRepository(FilesystemStorage(book_dir))


def template_text(name: str, fallback: str) -> str:
    template = repo_root() / "docs" / "templates" / name
    if template.is_file():
        return template.read_text(encoding="utf-8")
    return fallback


def create_support_files(book_dir: Path) -> None:
    glossary_fallback = """# Glossary

| Original | Translation | Type | Notes |
| --- | --- | --- | --- |
"""
    style_fallback = """# Style Guide

## Narration

- Point of view:
- Narrative distance:
- Register:
- Typical sentence length and movement:

## Prose tendencies

- Terse or expansive:
- Plain or lexically rich:
- Restrained or expressive:

## Character voices

## Recurring stylistic decisions

## Ambiguities to preserve

## Review notes
"""
    (book_dir / "glossary.md").write_text(template_text("glossary.md", glossary_fallback), encoding="utf-8")
    (book_dir / "style-guide.md").write_text(template_text("style-guide.md", style_fallback), encoding="utf-8")


def require_compatible_workflow_revision(slug: str) -> None:
    """Block writes by a different installation revision than the pinned book.

    Existing read-only diagnostics remain usable. An unrecorded installation
    retains its legacy behavior; it cannot claim pin compatibility.
    """
    installed = repo_root() / ".book-translator-install.json"
    if not isinstance(slug, str) or Path(slug).name != slug or slug in {".", ".."}:
        raise BookError("unsafe book slug")
    book_metadata = repo_root() / "books" / slug / "metadata.json"
    if not installed.is_file() or not book_metadata.is_file():
        return
    try:
        installation = json.loads(installed.read_text(encoding="utf-8"))
        metadata = json.loads(book_metadata.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise BookError(f"cannot verify pinned workflow revision: {exc}") from exc

    if not isinstance(installation, dict) or not isinstance(metadata, dict):
        raise BookError("cannot verify pinned workflow revision: invalid metadata")
    workflow = metadata.get("workflow")
    installed_revision = installation.get("resolved_revision")
    book_revision = workflow.get("resolved_revision") if isinstance(workflow, dict) else None
    if (not isinstance(installed_revision, str) or not installed_revision.strip()
            or not isinstance(book_revision, str) or not book_revision.strip()):
        raise BookError("a concrete installed and book workflow revision is required before writing")
    if installed_revision != book_revision:
        raise BookError(
            f"book requires workflow revision {book_revision}; "
            f"installed revision is {installed_revision}; select the pinned installation"
        )


def workflow_provenance() -> dict[str, str | None]:
    provenance = {
        "repository": CANONICAL_REPOSITORY,
        "requested_ref": None,
        "resolved_revision": None,
    }
    install_path = repo_root() / ".book-translator-install.json"
    if not install_path.is_file():
        return provenance

    try:
        install = json.loads(install_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BookError(f"Invalid .book-translator-install.json: {exc}") from exc

    repository = install.get("canonical_repository")
    if repository:
        provenance["repository"] = str(repository)
    requested_ref = install.get("requested_ref")
    resolved_revision = install.get("resolved_revision")
    provenance["requested_ref"] = str(requested_ref) if requested_ref is not None else None
    provenance["resolved_revision"] = str(resolved_revision) if resolved_revision is not None else None
    return provenance


def extract_command(args: argparse.Namespace) -> int:
    source = Path(args.source).expanduser().resolve()
    if not source.is_file():
        raise BookError(f"Source file does not exist: {source}")

    source_format = detect_format(source)
    slug = slugify(args.slug or source.stem)
    book_dir = book_dir_for(slug)
    if (book_dir / "metadata.json").exists() or (book_dir / "progress.json").exists():
        raise BookError(f"Book '{slug}' is already initialized; refusing to overwrite existing progress.")

    for directory in ("source", "extracted", "translated", "output"):
        (book_dir / directory).mkdir(parents=True, exist_ok=True)

    stored_source = book_dir / "source" / source.name
    if source != stored_source.resolve():
        if stored_source.exists():
            raise BookError(f"Source already exists and would be overwritten: {stored_source}")
        shutil.copy2(source, stored_source)

    chapters, detected = extract_chapters(stored_source, source_format)
    preserve_layout = source_format == "epub" and needs_preserved_xhtml(stored_source)
    coverage = None
    if source_format == "epub":
        try:
            coverage = (
                preserve_audit(stored_source, chapters) if preserve_layout else
                audit_epub(stored_source, chapters,
                           extract_document=split_html_document, decode_text=decode_text)
            )
        except (SourceCoverageError, PreservedEpubError) as exc:
            raise BookError(f"EPUB source coverage blocked: {exc}") from exc
    cover_path = None
    if coverage is not None:
        cover_records = [
            record["cover_image"] for record in coverage["documents"]
            if isinstance(record, dict) and "cover_image" in record
        ]
        if len(cover_records) > 1:
            raise BookError("Multiple cover images cannot be preserved unambiguously")
        if cover_records:
            cover = cover_records[0]
            suffix = Path(cover["path"]).suffix.lower()
            if suffix not in {".jpeg", ".jpg", ".png", ".gif"}:
                raise BookError("Unsupported embedded cover extension")
            cover_path = (Path("source") / ("cover" + suffix)).as_posix()
            with zipfile.ZipFile(stored_source) as archive:
                data = archive.read(cover["path"])
            if hashlib.sha256(data).hexdigest() != cover["sha256"]:
                raise BookError("Embedded cover differs from coverage attestation")
            target = book_dir / cover_path
            if target.exists():
                raise BookError("Refusing to overwrite existing cover asset")
            target.write_bytes(data)
    chapter_records: list[dict] = []
    used_slugs: set[str] = set()

    for number, chapter in enumerate(chapters, start=1):
        base_slug = slugify(chapter.title)[:80] or f"chapter-{number:03d}"
        chapter_slug = base_slug
        suffix = 2
        while chapter_slug in used_slugs:
            chapter_slug = f"{base_slug}-{suffix}"
            suffix += 1
        used_slugs.add(chapter_slug)

        filename = f"{number:03d}-{chapter_slug}.md"
        source_rel = Path("extracted") / filename
        translation_rel = Path("translated") / filename
        if source_format == "epub":
            # Coverage hashes the UTF-8 bytes before any platform newline conversion.
            (book_dir / source_rel).write_bytes(chapter.content.encode("utf-8"))
        else:
            (book_dir / source_rel).write_text(chapter.content, encoding="utf-8")
        chapter_records.append(
            {
                "unit_id": canonical_unit_id(number),
                "number": number,
                "title": chapter.title,
                "slug": chapter_slug,
                "source_path": source_rel.as_posix(),
                "translation_path": translation_rel.as_posix(),
                "status": "extracted",
            }
        )

    workflow = workflow_provenance()
    workflow["review_evidence"] = REVIEW_EVIDENCE_VERSION
    metadata = {
        "schema_version": SCHEMA_VERSION,
        "title": args.title or detected.get("title") or source.stem,
        "author": args.author or detected.get("author"),
        "source_language": args.source_language or detected.get("source_language") or "unknown",
        "target_language": args.target_language,
        "source_format": source_format,
        **({"layout_mode": PRESERVE_MODE} if preserve_layout else {}),
        **({"cover_path": cover_path} if cover_path is not None else {}),
        "source_file": source.name,
        "chapter_count": len(chapter_records),
        "imported_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "workflow": workflow,
    }
    progress = {
        "schema_version": SCHEMA_VERSION,
        "book_slug": slug,
        "chapters": chapter_records,
    }
    review_ledger = {
        "schema_version": SCHEMA_VERSION,
        "book_slug": slug,
        "next_sequence": 1,
        "records": [],
    }

    repository = state_repository(book_dir)
    try:
        repository.create("metadata.json", SchemaKind.METADATA, metadata)
        repository.create("progress.json", SchemaKind.PROGRESS, progress)
        repository.create("review-ledger.json", SchemaKind.REVIEW_LEDGER, review_ledger)
    except (SchemaError, RepositoryError, StorageError) as exc:
        raise BookError(f"Cannot write workflow state for books/{slug}: {exc}") from exc
    create_support_files(book_dir)
    if coverage is not None:
        (book_dir / COVERAGE_PATH).write_text(
            json.dumps(coverage, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    print(f"Extracted {len(chapter_records)} chapter(s) into books/{slug}/extracted/")
    return 0


def load_book(slug: str) -> tuple[Path, dict, dict]:
    book_dir = book_dir_for(slug)
    if not book_dir.is_dir():
        raise BookError(f"Book directory does not exist: books/{slug}")
    metadata_path = book_dir / "metadata.json"
    progress_path = book_dir / "progress.json"
    if not metadata_path.is_file():
        raise BookError(f"Missing metadata.json for books/{slug}")
    if not progress_path.is_file():
        raise BookError(f"Missing progress.json for books/{slug}")

    repository = state_repository(book_dir)
    try:
        metadata = repository.read(
            "metadata.json",
            SchemaKind.METADATA
        ).data
        progress = repository.read(
            "progress.json",
            SchemaKind.PROGRESS
        ).data
    except (SchemaError, RepositoryError, StorageError) as exc:
        raise BookError(f"Invalid workflow state in books/{slug}: {exc}") from exc
    return book_dir, metadata, progress


def _review_artifact_reader(book_dir: Path):
    root = book_dir.resolve(strict=False)

    def read(relative_path: str) -> bytes:
        target = (root / relative_path).resolve(strict=False)
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise OSError(f"artifact path escapes book workspace: {relative_path}") from exc
        return target.read_bytes()

    return read


def validate_book(
    slug: str,
    *,
    check_review_evidence: bool = True,
    loaded_state: tuple[Path, dict, dict] | None = None,
) -> tuple[list[str], list[str]]:
    """Validate a workspace; reuse a freshly loaded state within one preflight."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        book_dir, metadata, progress = (
            load_book(slug) if loaded_state is None else loaded_state
        )
    except BookError as exc:
        return [str(exc)], []

    for directory in ("source", "extracted", "translated", "output"):
        if not (book_dir / directory).is_dir():
            errors.append(f"Missing directory: {directory}/")

    for required in ("glossary.md", "style-guide.md"):
        if not (book_dir / required).is_file():
            errors.append(f"Missing {required}")

    source_file = metadata.get("source_file")
    if not source_file or not (book_dir / "source" / str(source_file)).is_file():
        errors.append(f"Source file declared in metadata.json does not exist: source/{source_file}")

    workflow = metadata.get("workflow")
    if workflow is None:
        warnings.append("metadata.json has no workflow provenance; this may be a legacy book workspace")
    elif not isinstance(workflow, dict):
        errors.append("metadata.json workflow must be an object")
    else:
        if workflow.get("repository") != CANONICAL_REPOSITORY:
            warnings.append(f"metadata workflow repository is {workflow.get('repository')!r}, expected {CANONICAL_REPOSITORY!r}")
        if not workflow.get("resolved_revision"):
            warnings.append("metadata workflow resolved_revision is unavailable; exact workflow reproducibility is not guaranteed")

    chapters = progress.get("chapters")
    if not isinstance(chapters, list):
        errors.append("progress.json must contain a chapters array")
        chapters = []

    if metadata.get("chapter_count") != len(chapters):
        errors.append(
            f"metadata chapter_count={metadata.get('chapter_count')} does not match progress chapters={len(chapters)}"
        )

    numbers = [chapter.get("number") for chapter in chapters if isinstance(chapter, dict)]
    if len(numbers) != len(set(numbers)):
        errors.append("Chapter numbers are not unique")
    if numbers and numbers != list(range(1, len(numbers) + 1)):
        errors.append("Chapter numbers must be continuous and ordered from 1")

    slugs = [chapter.get("slug") for chapter in chapters if isinstance(chapter, dict)]
    if len(slugs) != len(set(slugs)):
        errors.append("Chapter slugs are not unique")

    unit_ids = [
        chapter.get("unit_id")
        for chapter in chapters
        if isinstance(chapter, dict) and chapter.get("unit_id") is not None
    ]
    if unit_ids and len(unit_ids) != len(chapters):
        errors.append("Stable unit IDs must be present on every unit once source revisions are enabled")
    if len(unit_ids) != len(set(unit_ids)):
        errors.append("Stable unit IDs are not unique")

    referenced_extracted: set[str] = set()
    for chapter in chapters:
        if not isinstance(chapter, dict):
            errors.append("Every chapter entry must be an object")
            continue
        number = chapter.get("number")
        status = chapter.get("status")
        source_path = chapter.get("source_path")
        translation_path = chapter.get("translation_path")

        if status not in ALLOWED_STATUSES:
            errors.append(f"Chapter {number}: invalid status '{status}'")

        if not source_path:
            errors.append(f"Chapter {number}: missing source_path")
        else:
            source_chapter = book_dir / source_path
            referenced_extracted.add(Path(source_path).as_posix())
            if status in {"extracted", "translated", "reviewed"} and not source_chapter.is_file():
                errors.append(f"Chapter {number}: missing extracted chapter {source_path}")

        if not translation_path:
            errors.append(f"Chapter {number}: missing translation_path")
        elif status in {"translated", "reviewed"}:
            translated = book_dir / translation_path
            if not translated.is_file():
                errors.append(f"Chapter {number}: status={status} but translation is missing: {translation_path}")
            elif not translated.read_text(encoding="utf-8").strip():
                errors.append(f"Chapter {number}: translation file is empty: {translation_path}")

    extracted_dir = book_dir / "extracted"
    if extracted_dir.is_dir():
        actual = {path.relative_to(book_dir).as_posix() for path in extracted_dir.glob("*.md")}
        historical = historical_extracted_paths(state_repository(book_dir))
        for path in sorted(actual - referenced_extracted - historical):
            errors.append(f"Extracted chapter is not referenced in active or historical source revisions: {path}")
        for path in sorted(referenced_extracted - actual):
            errors.append(f"progress.json references missing extracted chapter: {path}")

    if check_review_evidence and isinstance(workflow, dict) and workflow.get("review_evidence") == REVIEW_EVIDENCE_VERSION:
        repository = state_repository(book_dir)
        ledger_valid = False
        try:
            ledger = repository.read("review-ledger.json", SchemaKind.REVIEW_LEDGER)
        except (SchemaError, RepositoryError, StorageError) as exc:
            errors.append(f"review-ledger.json is required and must be valid: {exc}")
        else:
            if ledger.data.get("book_slug") != progress.get("book_slug"):
                errors.append(
                    "review-ledger.json book_slug does not match progress.json book_slug"
                )
            else:
                ledger_valid = True

        if ledger_valid:
            manager = ReviewLedgerManager(
                repository,
                artifact_reader=_review_artifact_reader(book_dir),
            )
            for chapter in chapters:
                if not isinstance(chapter, dict) or chapter.get("status") != "reviewed":
                    continue
                number = chapter.get("number")
                try:
                    resolution = manager.resolve_unit(progress, metadata, number)
                except ReviewEvidenceError as exc:
                    errors.append(f"Chapter {number}: review-ledger validation failed: {exc}")
                    continue
                if resolution.state != "pass":
                    errors.append(
                        f"Chapter {number}: status=reviewed requires current PASS review evidence; "
                        f"review state={resolution.state}"
                    )

    return errors, warnings


def validate_command(args: argparse.Namespace) -> int:
    errors, warnings = validate_book(args.slug)
    for warning in warnings:
        print(f"WARNING: {warning}")
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"books/{args.slug}: valid")
    return 0


def build_command(args: argparse.Namespace) -> int:
    errors, _ = validate_book(args.slug)
    if errors:
        raise BookError("Book structure is invalid; run validate first:\n- " + "\n- ".join(errors))

    book_dir, _, progress = load_book(args.slug)
    if not args.allow_unreviewed:
        from workflow.waves import WaveManager, WaveError
        from workflow.filesystem import FilesystemStorage
        try:
            waves = WaveManager(FilesystemStorage(book_dir))
            if waves.active() is not None:
                raise BookError("Cannot build final output while a literary wave is active")
            if waves.impact_queue():
                raise BookError("Cannot build final output with pending literary impact reviews")
        except WaveError as exc:
            raise BookError(f"Cannot verify literary wave completion: {exc}") from exc
    parts: list[str] = []
    incomplete: list[int] = []

    allowed = {"reviewed"} if not args.allow_unreviewed else {"translated", "reviewed"}
    for chapter in progress["chapters"]:
        if chapter["status"] not in allowed:
            incomplete.append(chapter["number"])
            continue
        translation = book_dir / chapter["translation_path"]
        if not translation.is_file() or not translation.read_text(encoding="utf-8").strip():
            incomplete.append(chapter["number"])
            continue
        parts.append(translation.read_text(encoding="utf-8").rstrip())

    if incomplete:
        requirement = "translated/reviewed" if args.allow_unreviewed else "reviewed"
        raise BookError(
            f"Cannot build: chapters not {requirement}: " + ", ".join(map(str, incomplete))
        )

    output_name = args.output or f"{args.slug}.md"
    output_path = book_dir / "output" / output_name
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n\n".join(parts).rstrip() + "\n", encoding="utf-8")
    print(f"Built {len(parts)} chapter(s): {output_path.relative_to(repo_root()).as_posix()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Book Translator structural workflow helper.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    extract = subparsers.add_parser("extract", help="Detect source format and create a book workspace.")
    extract.add_argument("source", help="Path to EPUB/HTML/XHTML/TXT/Markdown source file.")
    extract.add_argument("--slug", help="Book directory slug. Defaults to source filename.")
    extract.add_argument("--title", help="Override detected title.")
    extract.add_argument("--author", help="Override detected author.")
    extract.add_argument("--source-language", help="Override detected source language.")
    extract.add_argument("--target-language", required=True, help="Target language code/name, e.g. ru.")
    extract.set_defaults(func=extract_command)

    validate = subparsers.add_parser("validate", help="Validate one book workspace.")
    validate.add_argument("slug", help="Book slug under books/.")
    validate.set_defaults(func=validate_command)

    build = subparsers.add_parser("build", help="Build Markdown output from chapter translations.")
    build.add_argument("slug", help="Book slug under books/.")
    build.add_argument("--output", help="Output filename under books/<slug>/output/.")
    build.add_argument(
        "--allow-unreviewed",
        action="store_true",
        help="Allow building a preview from translated but not yet reviewed chapters.",
    )
    build.set_defaults(func=build_command)

    register_patch_command(subparsers, repo_root())
    register_claim_commands(subparsers, repo_root())
    register_review_commands(subparsers, repo_root())
    register_editorial_reopen_command(subparsers, repo_root())
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        # Only mutating commands require a pinned installation match.
        # Read-only commands still allow recovery and diagnosis of old books.
        readonly = {
            "validate", "status", "resume", "session-next", "benchmark-sessions",
            "wave-plan", "wave-status", "memory-impact", "memory-context",
        }
        if getattr(args, "slug", None) and args.command != "extract":
            mutating = args.command not in readonly
            if args.command == "plan-sessions":
                mutating = bool(args.save)
            if mutating:
                require_compatible_workflow_revision(args.slug)
        return args.func(args)
    except (BookError, ClaimCliError, PatchCliError, ReviewCliError, EditorialReopenError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
