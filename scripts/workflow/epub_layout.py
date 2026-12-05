"""Explicit, source-bound PDF/Markdown layout inputs for the ordinary EPUB renderer."""

from __future__ import annotations

import hashlib
import json
import re
import io
import posixpath
import zipfile
from xml.etree import ElementTree as ET
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Mapping
from html import escape

from .claims import unit_id_for_chapter
from .epub_output import EpubOutputError

MODE = "pdf_markdown_assets_v1"
HASH = re.compile(r"[0-9a-f]{64}")
ASSET_ID = re.compile(r"[a-z][a-z0-9-]{0,63}")
UNIT_ID = re.compile(r"chapter-[0-9]{6}")
MARKER = "<!-- bt-scene-break -->"
MAX_MANIFEST = 1024 * 1024
MAX_ASSET = 32 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise EpubOutputError("PDF/Markdown layout: " + message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fields(value, keys, label):
    require(isinstance(value, dict) and set(value) == set(keys.split()), "invalid " + label)
    return value


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def read_local(root, relative, limit=None):
    require(isinstance(relative, str) and relative and
            not any(c in relative for c in ("\\", ":", "\x00")) and
            all(p not in ("", ".", "..") for p in relative.split("/")),
            "unsafe local path")
    path = root.resolve()
    for part in relative.split("/"):
        path = path / part
        require(not path.is_symlink(), "symlink is not permitted")
    require(path.is_file(), "missing local file: " + relative)
    try:
        with path.open("rb") as stream:
            data = stream.read() if limit is None else stream.read(limit + 1)
    except OSError as exc:
        raise EpubOutputError("cannot read local layout input") from exc
    require(limit is None or len(data) <= limit, "local file exceeds size limit")
    return data


def checked_bytes(root, record, limit=None):
    require(isinstance(record["sha256"], str) and HASH.fullmatch(record["sha256"]),
            "invalid SHA-256")
    data = read_local(root, record["path"], limit)
    require(digest(data) == record["sha256"], "local file SHA-256 mismatch: " + record["path"])
    return data


def jpeg_dimensions(data):
    """Inspect JPEG frame header without transcoding (not a full pixel decoder)."""
    require(data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9"), "invalid JPEG signature")
    pos = 2
    while pos < len(data) - 2:
        require(data[pos] == 255, "invalid JPEG marker")
        while pos < len(data) and data[pos] == 255:
            pos += 1
        require(pos < len(data), "truncated JPEG")
        marker = data[pos]
        pos += 1
        require(pos + 2 <= len(data), "truncated JPEG segment")
        size = int.from_bytes(data[pos:pos+2], "big")
        require(size >= 2 and pos + size <= len(data), "invalid JPEG segment")
        if marker in (0xC0, 0xC1, 0xC2):
            require(size >= 8, "invalid JPEG frame")
            height = int.from_bytes(data[pos+3:pos+5], "big")
            width = int.from_bytes(data[pos+5:pos+7], "big")
            require(width > 0 and height > 0, "invalid JPEG dimensions")
            return width, height
        require(marker not in (0xDA, 0xD9), "JPEG has no supported frame")
        pos += size
    raise EpubOutputError("JPEG has no supported frame")


def is_scene_marker(line):
    """Recognize only the two standalone spellings, allowing surrounding whitespace."""
    return line.strip() in (MARKER, "***")


def scene_marker_positions(markdown):
    """Map zero-based line positions to one-based scene ordinals outside fences."""
    fence = None
    positions = {}
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for index, line in enumerate(lines):
        stripped = line.strip()
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            continue
        if stripped.startswith(chr(96) * 3):
            fence = chr(96) * 3
        elif stripped.startswith("~~~"):
            fence = "~~~"
        elif is_scene_marker(line):
            positions[index] = len(positions) + 1
    require(fence is None, "unterminated Markdown fence")
    return positions


def marker_count(markdown):
    return len(scene_marker_positions(markdown))


@dataclass(frozen=True)
class Asset:
    name: str
    content: bytes
    sha256: str
    path: str
    width: int
    height: int

    def image(self, alt, kind):
        return (f'<img class="bt-{kind}" src="../images/{escape(self.name, quote=True)}" '
                f'alt="{escape(alt, quote=True)}" width="{self.width}" height="{self.height}"/>')


@dataclass(frozen=True)
class UnitLayout:
    markdown: str
    scene_count: int
    scenes: Mapping[int, str]
    leading: tuple[str, ...]


@dataclass(frozen=True)
class Layout:
    units: Mapping[str, UnitLayout]
    assets: Mapping[str, Asset]
    targets: Mapping[str, str]
    cover: Asset | None
    identity: dict


def validate_modified(value):
    """Require EPUB's canonical UTC timestamp with seconds, no clock fallback."""
    require(isinstance(value, str) and
            re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value),
            "modified must be UTC YYYY-MM-DDTHH:MM:SSZ")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise EpubOutputError("PDF/Markdown layout: invalid modified timestamp") from exc
    return value


def validate_identity(value):
    fields(value, "mode manifest_sha256 asset_sha256 modified", "output layout identity")
    validate_modified(value["modified"])
    require(value["mode"] == MODE, "unknown layout profile")
    require(isinstance(value["manifest_sha256"], str) and HASH.fullmatch(value["manifest_sha256"]),
            "invalid manifest hash")
    require(isinstance(value["asset_sha256"], dict) and all(
        isinstance(k, str) and ASSET_ID.fullmatch(k) and isinstance(v, str) and HASH.fullmatch(v)
        for k, v in value["asset_sha256"].items()), "invalid asset hashes")


def load_layout(root: Path, relative: str, metadata, progress, snapshot):
    require(metadata.get("source_format", "").lower() in ("pdf", "markdown", "md"),
            "only PDF/Markdown sources are supported")
    require(metadata.get("layout_mode") != "original_xhtml_v1", "incompatible preserve mode")
    raw = read_local(root, relative, MAX_MANIFEST)
    try:
        doc = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, UnicodeError) as exc:
        raise EpubOutputError("invalid layout JSON") from exc
    fields(doc, "mode workflow_revision source_revision_id source_sha256 pdf units assets placements targets modified",
           "layout manifest")
    modified = validate_modified(doc["modified"])
    require(doc["mode"] == MODE, "unknown layout profile")
    require(doc["workflow_revision"] == snapshot["workflow_revision"], "stale workflow revision")
    source = snapshot["metadata"]
    require(isinstance(doc["source_revision_id"], str) and doc["source_revision_id"] and
            doc["source_revision_id"] == source["source_revision_id"], "stale source revision")
    require(isinstance(doc["source_sha256"], str) and HASH.fullmatch(doc["source_sha256"]) and
            doc["source_sha256"] == source["source_sha256"], "stale source hash")
    pdf = fields(doc["pdf"], "path sha256", "PDF identity")
    # The original PDF can remain external when the canonical source identity is PDF.
    if pdf["path"] is None:
        require(metadata["source_format"].lower() == "pdf" and
                pdf["sha256"] == doc["source_sha256"], "unverified PDF identity")
    else:
        require(isinstance(pdf["path"], str) and pdf["path"].lower().endswith(".pdf"),
                "expected a local PDF")
        require(checked_bytes(root, pdf).startswith(b"%PDF-"), "invalid PDF signature")
        if metadata["source_format"].lower() == "pdf":
            require(pdf["sha256"] == doc["source_sha256"], "PDF differs from canonical source")

    require(isinstance(doc["units"], list) and len(doc["units"]) == len(snapshot["units"]),
            "unit coverage mismatch")
    units = {}
    for chapter, current, entry in zip(progress["chapters"], snapshot["units"], doc["units"]):
        fields(entry, "unit_id source_sha256 translation_sha256 scene_count", "unit binding")
        uid = unit_id_for_chapter(chapter)
        require(uid == current["unit_id"] == entry["unit_id"] and uid not in units,
                "unit order or identity mismatch")
        source_bytes = read_local(root, chapter["source_path"])
        target_bytes = read_local(root, chapter["translation_path"])
        require(digest(source_bytes) == entry["source_sha256"] and
                digest(target_bytes) == entry["translation_sha256"] == current["translation_sha256"],
                "stale unit hash: " + uid)
        try:
            source_md, target_md = source_bytes.decode("utf-8"), target_bytes.decode("utf-8")
        except UnicodeError as exc:
            raise EpubOutputError("layout units must be UTF-8 Markdown") from exc
        count = entry["scene_count"]
        require(type(count) is int and count >= 0 and
                marker_count(source_md) == marker_count(target_md) == count,
                "scene count mismatch: " + uid)
        units[uid] = UnitLayout(target_md, count, {}, ())

    require(isinstance(doc["assets"], list), "assets must be an array")
    assets = {}
    paths = set()
    names = set()
    cover = None
    for entry in doc["assets"]:
        fields(entry, "id path media_type size_bytes sha256", "asset")
        aid = entry["id"]
        require(isinstance(aid, str) and ASSET_ID.fullmatch(aid) and aid not in assets,
                "invalid or duplicate asset ID")
        require(isinstance(entry["path"], str) and entry["path"].lower().endswith((".jpg", ".jpeg")) and
                entry["path"] not in paths and entry["media_type"] == "image/jpeg", "invalid JPEG asset")
        data = checked_bytes(root, entry, MAX_ASSET)
        require(type(entry["size_bytes"]) is int and entry["size_bytes"] == len(data),
                "asset size mismatch")
        width, height = jpeg_dimensions(data)
        is_cover = entry["path"] == metadata.get("cover_path")
        name = Path(entry["path"]).name if is_cover else "layout-" + aid + ".jpg"
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) and name not in names,
                "unsafe or duplicate package asset name")
        asset = Asset(name, data, entry["sha256"], entry["path"], width, height)
        if is_cover:
            require(snapshot["cover"] and snapshot["cover"]["sha256"] == asset.sha256,
                    "cover differs from canonical cover")
            cover = asset
        names.add(name)
        paths.add(entry["path"])
        assets[aid] = asset
    require(not metadata.get("cover_path") or cover is not None, "existing cover must be declared")
    require(isinstance(doc["placements"], list), "placements must be an array")
    used = set()
    singular = set()
    for entry in doc["placements"]:
        require(isinstance(entry, dict), "invalid placement")
        kind = entry.get("kind")
        require(kind in ("cover", "title", "scene-divider"), "unknown placement kind")
        fields(entry, "kind unit_id asset_id alt" + (" marker" if kind == "scene-divider" else ""),
               "placement")
        uid, aid, alt = entry["unit_id"], entry["asset_id"], entry["alt"]
        require(isinstance(uid, str) and uid in units and isinstance(aid, str) and aid in assets,
                "unknown placement unit or asset")
        require(isinstance(alt, str) and len(alt) <= 1000 and
                (kind == "scene-divider" or alt.strip()), "invalid asset alternative text")
        asset, unit = assets[aid], units[uid]
        require((kind == "cover") == (asset is cover), "cover placement must use existing cover")
        used.add(aid)
        image = asset.image(alt, kind)
        if kind == "scene-divider":
            marker = entry["marker"]
            require(type(marker) is int and 1 <= marker <= unit.scene_count and marker not in unit.scenes,
                    "missing or duplicate scene marker binding")
            unit.scenes[marker] = '<div class="bt-scene" role="separator">' + image + '</div>'
        else:
            require(kind not in singular and not unit.leading, "duplicate page placement")
            singular.add(kind)
            units[uid] = UnitLayout(unit.markdown, unit.scene_count, unit.scenes, (image,))
    require(used == set(assets), "unplaced assets")
    require(cover is None or "cover" in singular, "existing cover placement missing")

    targets = doc["targets"]
    require(isinstance(targets, dict) and all(
        isinstance(uid, str) and uid in units and fragment == "bt-unit-" + uid
        for fragment, uid in targets.items()), "invalid stable link target")
    identity = {"mode": MODE, "manifest_sha256": digest(raw), "modified": modified,
                "asset_sha256": {aid: asset.sha256 for aid, asset in assets.items()}}
    validate_identity(identity)
    return Layout(units, assets, targets, cover, identity)


def validate_layout_package(content: bytes, layout: Layout):
    """Check the emitted resources, links, placements and unmodified body text."""
    from .epub_output import render_markdown_xhtml
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        package = ET.fromstring(archive.read("EPUB/package.opf"))
        expected_modified = validate_modified(layout.identity["modified"])
        modified_nodes = package.findall(".//{http://www.idpf.org/2007/opf}meta[@property='dcterms:modified']")
        metadata_nodes = package.findall("./{http://www.idpf.org/2007/opf}metadata/"
                                         "{http://www.idpf.org/2007/opf}meta[@property='dcterms:modified']")
        require(len(modified_nodes) == 1 and len(metadata_nodes) == 1 and
                metadata_nodes[0].text == expected_modified and
                "refines" not in metadata_nodes[0].attrib and len(metadata_nodes[0]) == 0,
                "package must contain exactly one matching dcterms:modified metadata element")
        items = {item.attrib["id"]: item for item in package.findall(".//{*}manifest/{*}item")}
        docs = [items[node.attrib["idref"]].attrib["href"]
                for node in package.findall(".//{*}spine/{*}itemref")]
        require(len(docs) == len(layout.units), "package unit count mismatch")
        declared = {item.attrib["href"]: item.attrib["media-type"] for item in items.values()}
        require(len(declared) == len(items), "duplicate package resource href")
        asset_files = {"images/" + asset.name: asset for asset in layout.assets.values()}
        for path, asset in asset_files.items():
            require(declared.get(path) == "image/jpeg" and "EPUB/" + path in archive.namelist()
                    and archive.read("EPUB/" + path) == asset.content,
                    "package asset differs from declared bytes")
        require({path for path, media in declared.items() if media.startswith("image/")} == set(asset_files),
                "unexpected image in package manifest")

        unit_files = dict(zip(layout.units, docs))
        roots = {path: ET.fromstring(archive.read("EPUB/" + path)) for path in docs}
        seen_targets = set()
        for uid, unit in layout.units.items():
            path = unit_files[uid]
            body = roots[path].find(".//{*}body")
            require(body is not None, "missing unit body")
            # For the text baseline, substitute only the approved placements
            # with text-free rules. Unmapped stars still use the legacy renderer,
            # including its original paragraph grouping; fenced stars are text.
            baseline_layout = replace(
                unit, scenes={ordinal: "<hr/>" for ordinal in unit.scenes}, leading=()
            )
            baseline = ET.fromstring(render_markdown_xhtml(
                "Validation", unit.markdown, language="und", defer_fragment_validation=True,
                unit_layout=baseline_layout,
            )).find(".//{*}body")
            # Leading images and generated anchors must not change the text stream.
            # Compare text tokens, ignoring formatting-only whitespace.
            normalized = lambda node: " ".join("".join(node.itertext()).split())
            require(normalized(body) == normalized(baseline), "rendered unit text changed")
            expected_images = [ET.fromstring(markup) for markup in unit.leading]
            expected_images += [ET.fromstring(markup).find("img") for _, markup in sorted(unit.scenes.items())]
            actual_images = list(body.iter("{http://www.w3.org/1999/xhtml}img"))
            require([node.attrib for node in actual_images] == [node.attrib for node in expected_images],
                    "image placements differ from declared order")
            require(len(list(body.iter("{http://www.w3.org/1999/xhtml}hr"))) ==
                    len(list(baseline.iter("{http://www.w3.org/1999/xhtml}hr"))) - len(unit.scenes),
                    "unreplaced scene markers differ")
            for image in actual_images:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), image.attrib["src"]))
                require(target in asset_files, "image reference is not a declared resource")
            for anchor in body.iter("{http://www.w3.org/1999/xhtml}a"):
                href = anchor.attrib.get("href", "")
                destination, sep, fragment = href.partition("#")
                if not sep or not fragment.startswith("bt-unit-") or "://" in destination:
                    continue
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), destination)) if destination else path
                require(fragment in layout.targets and target == unit_files[layout.targets[fragment]],
                        "stable href points to the wrong unit")
                require(sum(node.attrib.get("id") == fragment for node in roots[target].iter()) == 1,
                        "stable href has no unique anchor")
                seen_targets.add(fragment)
        require(seen_targets == set(layout.targets), "package stable links differ from manifest")
