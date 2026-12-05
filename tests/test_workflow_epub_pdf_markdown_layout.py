import base64
import copy
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from workflow.epub_cli import EpubCliError, _build_identity
from workflow.epub_layout import (MODE, UnitLayout, digest, load_layout, marker_count,
                                  validate_layout_package)
from workflow.epub_output import (
    EpubOutputError, build_epub_bytes, build_input_snapshot,
    build_output_manifest, input_fingerprint, render_markdown_xhtml, validate_epub_bytes,
)

# Generated with Pillow: Image.new("L", (2, 2), 255).save(
#     buffer, format="JPEG", quality=85, optimize=True, progressive=False).
# Independently decoded and verified; tests require only the standard library.
JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAUDBAQEAwUEBAQFBQUGBwwIBwcHBw8LCwkMEQ8SEhEPERETFhwXExQaFRERGCEYGh0dHx8fExciJCIeJBweHx7/wAALCAACAAIBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACP/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AZb//2Q=="
)


class PdfMarkdownLayoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.book = self.root / "books" / "sample"
        self.book.mkdir(parents=True)
        pdf = b"%PDF-1.4\n% synthetic identity fixture\n%%EOF\n"
        self.write("input.pdf", pdf)
        self.metadata = {
            "title": "Synthetic", "target_language": "en",
            "source_format": "pdf", "source_file": "input.pdf",
            "source": {"revision_id": "source-000001", "sha256": digest(pdf)},
            "workflow": {"resolved_revision": "test-revision"},
            "cover_path": "assets/cover.jpg",
        }
        self.progress = {"book_slug": "sample", "chapters": []}
        self.payloads = []
        self.bindings = []
        texts = [
            "# Contents\n\n[Destination](#bt-unit-chapter-000007)\n",
            "# Destination\n\nBefore.\n\n<!-- bt-scene-break -->\n\nBetween.\n\n<!-- bt-scene-break -->\n\nAfter.\n",
        ]
        for number, (uid, markdown) in enumerate(zip(
                ["chapter-000009", "chapter-000007"], texts), 1):
            source = f"source/{number}.md"
            translated = f"translated/{number}.md"
            self.write(source, markdown.encode())
            self.write(translated, markdown.encode())
            self.progress["chapters"].append({
                "unit_id": uid, "number": number, "title": f"Unit {number}",
                "slug": f"unit-{number}", "status": "translated",
                "source_path": source, "translation_path": translated,
            })
            self.payloads.append({"unit_id": uid, "number": number,
                                  "title": f"Unit {number}", "slug": f"unit-{number}",
                                  "markdown": markdown})
            self.bindings.append({"unit_id": uid, "source_sha256": digest(markdown.encode()),
                                  "translation_sha256": digest(markdown.encode()),
                                  "scene_count": 0 if number == 1 else 2})
        self.doc = {
            "mode": MODE, "workflow_revision": "test-revision",
            "modified": "2024-02-29T12:34:56Z",
            "source_revision_id": "source-000001", "source_sha256": digest(pdf),
            "pdf": {"path": "input.pdf", "sha256": digest(pdf)},
            "units": self.bindings, "assets": [],
            "placements": [
                {"kind": "cover", "unit_id": "chapter-000009", "asset_id": "cover", "alt": "Cover"},
                {"kind": "title", "unit_id": "chapter-000007", "asset_id": "title", "alt": "Title graphic"},
                {"kind": "scene-divider", "unit_id": "chapter-000007", "asset_id": "scene",
                 "marker": 1, "alt": ""},
                {"kind": "scene-divider", "unit_id": "chapter-000007", "asset_id": "scene",
                 "marker": 2, "alt": ""},
            ],
            "targets": {"bt-unit-chapter-000007": "chapter-000007"},
        }
        for aid in ("cover", "title", "scene"):
            path = f"assets/{aid}.jpg"
            self.write(path, JPEG)
            self.doc["assets"].append({"id": aid, "path": path, "media_type": "image/jpeg",
                                       "sha256": digest(JPEG), "size_bytes": len(JPEG)})
        self.snapshot = build_input_snapshot(self.metadata, self.progress, [],
                                             lambda p: (self.book / p).read_bytes(), preview=True)

    def write(self, path, content):
        target = self.book / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    def load(self):
        self.write("layout.json", json.dumps(self.doc).encode())
        return load_layout(self.book, "layout.json", self.metadata, self.progress, self.snapshot)

    def build(self, layout, units=None):
        snapshot = copy.deepcopy(self.snapshot)
        snapshot["build_config"]["layout"] = layout.identity
        return build_epub_bytes(book_slug="sample", title="Synthetic", author=None,
                                language="en", units=units or self.payloads,
                                fingerprint=input_fingerprint(snapshot),
                                cover={"name": "cover.jpg", "media_type": "image/jpeg", "content": JPEG},
                                layout=layout)

    def test_assets_spine_nav_stable_links_and_text(self):
        layout = self.load()
        data = self.build(layout)
        self.assertEqual(data, self.build(layout))
        validate_epub_bytes(data, expected_unit_count=2)
        validate_layout_package(data, layout)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            opf = ET.fromstring(z.read("EPUB/package.opf"))
            images = [i for i in opf.findall(".//{*}item") if i.attrib["media-type"] == "image/jpeg"]
            self.assertEqual(len(images), 3)
            self.assertEqual(sum(i.attrib.get("properties") == "cover-image" for i in images), 1)
            for item in images:
                self.assertEqual(z.read("EPUB/" + item.attrib["href"]), JPEG)
            first = z.read("EPUB/text/001-unit-1.xhtml")
            self.assertIn(b'href="002-unit-2.xhtml#bt-unit-chapter-000007"', first)
            second = z.read("EPUB/text/002-unit-2.xhtml")
            self.assertIn(b'id="bt-unit-chapter-000007"', second)
            self.assertEqual(second.count(b'src="../images/layout-scene.jpg"'), 2)
            self.assertIn(b'src="../images/layout-title.jpg"', second)
            self.assertLess(second.index(b"Before."), second.index(b"layout-scene.jpg"))
            self.assertLess(second.index(b"layout-scene.jpg"), second.index(b"Between."))
            self.assertLess(second.index(b"Between."), second.rindex(b"layout-scene.jpg"))
            self.assertLess(second.rindex(b"layout-scene.jpg"), second.index(b"After."))
            self.assertNotIn(b"<hr", second)
        for payload, chapter in zip(self.payloads, self.progress["chapters"]):
            self.assertEqual((self.book / chapter["translation_path"]).read_text(), payload["markdown"])

    def test_optional_scene_and_default_off(self):
        self.doc["placements"].pop()
        layout = self.load()
        data = self.build(layout)
        validate_layout_package(data, layout)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertIn(b"<hr/>", z.read("EPUB/text/002-unit-2.xhtml"))
        ordinary = copy.deepcopy(self.payloads)
        ordinary[0]["markdown"] = "# Contents\n\nPlain text.\n"
        kwargs = dict(book_slug="sample", title="Synthetic", author=None, language="en",
                      units=ordinary, fingerprint="a" * 64)
        self.assertEqual(build_epub_bytes(**kwargs), build_epub_bytes(**kwargs, layout=None))
        with zipfile.ZipFile(io.BytesIO(build_epub_bytes(**kwargs))) as z:
            self.assertNotIn("EPUB/images/layout-scene.jpg", z.namelist())
            self.assertEqual(z.read("EPUB/text/002-unit-2.xhtml").count(b"<hr/>"), 2)

    def test_mixed_standalone_scene_markers_and_unmapped_legacy_rendering(self):
        markdown = (
            "# Destination\n\n"
            "Before.\n***\nBetween.\n\n"
            "~~~text\n***\n~~~\n\n"
            "```text\n***\n<!-- bt-scene-break -->\n```\n\n"
            "<!-- bt-scene-break -->\n\nAfter.\n\n"
            "***\n\n"
            "Ordinary **** and inline *** text.\n\n"
            "<!-- bt-scene-break -->\n\nEnd.\n"
        )
        chapter = self.progress["chapters"][1]
        for key in ("source_path", "translation_path"):
            self.write(chapter[key], markdown.encode())
        self.payloads[1]["markdown"] = markdown
        self.doc["units"][1].update(
            source_sha256=digest(markdown.encode()), translation_sha256=digest(markdown.encode()),
            scene_count=4,
        )
        self.snapshot = build_input_snapshot(self.metadata, self.progress, [],
                                             lambda p: (self.book / p).read_bytes(), preview=True)
        self.assertEqual(marker_count(markdown), 4)
        self.assertEqual(marker_count(markdown.replace("\n", "\r\n")), 4)
        self.assertEqual(marker_count("****\n* * *\ninline *** text\n"), 0)

        legacy = render_markdown_xhtml("Destination", markdown, language="en")
        no_placements = UnitLayout(markdown, 4, {}, ())
        self.assertEqual(legacy, render_markdown_xhtml(
            "Destination", markdown, language="en", unit_layout=no_placements
        ))
        layout = self.load()
        data = self.build(layout)
        validate_layout_package(data, layout)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            chapter_bytes = archive.read("EPUB/text/002-unit-2.xhtml")
        scene_src = b'src="../images/layout-scene.jpg"'
        self.assertEqual(chapter_bytes.count(scene_src), 2)
        first, second = chapter_bytes.index(scene_src), chapter_bytes.rindex(scene_src)
        self.assertLess(chapter_bytes.index(b"Before."), first)
        self.assertLess(first, chapter_bytes.index(b"Between."))
        self.assertLess(chapter_bytes.index(b"</pre>"), second)
        self.assertLess(second, chapter_bytes.index(b"After."))
        self.assertIn(b"<pre><code>***\n&lt;!-- bt-scene-break --&gt;</code></pre>", chapter_bytes)
        self.assertIn(b"<p>~~~text *** ~~~</p>", chapter_bytes)
        self.assertIn(b"<p>***</p>", chapter_bytes)
        self.assertEqual(chapter_bytes.count(b"<hr/>"), 1)
        for key in ("source_path", "translation_path"):
            self.assertEqual((self.book / chapter[key]).read_bytes(), markdown.encode())

    def test_fail_closed_bindings(self):
        for mutation in (
            lambda d: d["assets"][0].update(sha256="0" * 64),
            lambda d: d["assets"][0].update(path="../cover.jpg"),
            lambda d: d["assets"][0].update(media_type="image/png"),
            lambda d: d["assets"][0].update(size_bytes=1),
            lambda d: d["placements"].append(copy.deepcopy(d["placements"][-1])),
            lambda d: d["placements"][-1].update(marker=3),
            lambda d: d["targets"].update({"bt-unit-chapter-000008": "chapter-000008"}),
            lambda d: d["units"].reverse(),
            lambda d: d["units"][1].update(scene_count=3),
            lambda d: d["units"][0].update(translation_sha256="0" * 64),
            lambda d: d.update(source_revision_id="source-000002"),
        ):
            original = self.doc
            self.doc = copy.deepcopy(original)
            mutation(self.doc)
            with self.assertRaises(EpubOutputError):
                self.load()
            self.doc = original
        self.doc["targets"] = {}
        with self.assertRaisesRegex(EpubOutputError, "stable links"):
            self.build(self.load())

    def test_missing_asset_symlink_preserve(self):
        path = self.book / "assets/title.jpg"
        path.unlink()
        with self.assertRaisesRegex(EpubOutputError, "missing local file"):
            self.load()
        path.symlink_to(self.book / "assets/cover.jpg")
        with self.assertRaisesRegex(EpubOutputError, "symlink"):
            self.load()
        path.unlink()
        path.write_bytes(JPEG)
        self.metadata["layout_mode"] = "original_xhtml_v1"
        with self.assertRaisesRegex(EpubOutputError, "preserve"):
            self.load()

    def test_layout_identity_changes_and_manifest(self):
        first = self.load().identity
        self.doc["placements"][1]["alt"] = "Other approved alt"
        second = self.load().identity
        self.assertNotEqual(first, second)
        kwargs = dict(book_slug="sample", preview=True, artifact_path="output/sample.epub",
                      artifact_sha256="1" * 64, unit_count=2, input_fingerprint="2" * 64,
                      repository_commit=None, state_revisions={"metadata": "m", "progress": "p", "review_ledger": "r"})
        self.assertNotIn("layout", build_output_manifest(**kwargs))
        self.assertEqual(build_output_manifest(**kwargs, layout=first)["layout"], first)

    def test_modified_metadata_is_unique_deterministic_and_identity_bound(self):
        first = self.load()
        data = self.build(first)
        self.assertEqual(data, self.build(first))
        self.assertEqual(first.identity["modified"], self.doc["modified"])
        validate_layout_package(data, first)

        def modified_nodes(archive):
            package = ET.fromstring(archive.read("EPUB/package.opf"))
            return package.findall("./{http://www.idpf.org/2007/opf}metadata/"
                                   "{http://www.idpf.org/2007/opf}meta[@property='dcterms:modified']")

        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual([node.text for node in modified_nodes(archive)],
                             ["2024-02-29T12:34:56Z"])

        self.doc["modified"] = "2024-03-01T00:00:00Z"
        second = self.load()
        self.assertNotEqual(first.identity, second.identity)
        snapshots = []
        for layout in (first, second):
            snapshot = copy.deepcopy(self.snapshot)
            snapshot["build_config"]["layout"] = layout.identity
            snapshots.append(input_fingerprint(snapshot))
        self.assertNotEqual(*snapshots)
        self.assertNotEqual(data, self.build(second))
        with zipfile.ZipFile(io.BytesIO(self.build(second))) as archive:
            self.assertEqual([node.text for node in modified_nodes(archive)],
                             ["2024-03-01T00:00:00Z"])
        with self.assertRaisesRegex(EpubOutputError, "dcterms:modified"):
            validate_layout_package(data, second)

        # Removing or duplicating only the OPF element must fail validation.
        for replacement in (b"", b'<meta property="dcterms:modified">2024-02-29T12:34:56Z</meta>' * 2):
            buffer = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(buffer, "w") as target:
                for info in source.infolist():
                    member = source.read(info.filename)
                    if info.filename == "EPUB/package.opf":
                        member = member.replace(
                            b'<meta property="dcterms:modified">2024-02-29T12:34:56Z</meta>', replacement)
                    target.writestr(info, member)
            with self.assertRaisesRegex(EpubOutputError, "dcterms:modified"):
                validate_layout_package(buffer.getvalue(), first)

        ordinary = copy.deepcopy(self.payloads)
        ordinary[0]["markdown"] = "# Contents\n\nPlain text.\n"
        default = build_epub_bytes(book_slug="sample", title="Synthetic", author=None,
                                   language="en", units=ordinary, fingerprint="a" * 64)
        with zipfile.ZipFile(io.BytesIO(default)) as archive:
            self.assertEqual(modified_nodes(archive), [])

    def test_modified_manifest_rejects_missing_or_invalid_utc(self):
        for value in (None, "", 123, "2024-02-30T12:34:56Z",
                      "2024-02-29T24:00:00Z", "2024-02-29T12:34:60Z",
                      "2024-02-29T12:34:56+03:00", "2024-02-29T12:34:56+00:00",
                      "2024-02-29T12:34:56.000Z", "2024-02-29T12:34Z"):
            with self.subTest(value=value):
                self.doc["modified"] = value
                with self.assertRaisesRegex(EpubOutputError, "modified"):
                    self.load()
        del self.doc["modified"]
        with self.assertRaisesRegex(EpubOutputError, "layout manifest"):
            self.load()

    def test_review_gate_precedes_opt_in(self):
        docs = tuple(SimpleNamespace(data=data) for data in (self.metadata, self.progress, {}))
        with patch("workflow.epub_cli._load_state", return_value=docs), \
                patch("workflow.epub_cli.default_preflight", return_value=([], {"state": "verified"})), \
                patch("workflow.epub_cli.load_layout") as loader:
            with self.assertRaisesRegex(EpubCliError, "requires reviewed chapters"):
                _build_identity(self.root, "sample", preview=False, strict=True, layout_manifest="layout.json")
            loader.assert_not_called()
            for chapter in self.progress["chapters"]:
                chapter["status"] = "reviewed"
            with patch("workflow.epub_cli._resolutions", return_value=[
                    SimpleNamespace(state="stale", unit_id="chapter-000009")]):
                with self.assertRaisesRegex(EpubCliError, "requires current PASS"):
                    _build_identity(self.root, "sample", preview=False, strict=True, layout_manifest="layout.json")
            loader.assert_not_called()


if __name__ == "__main__":
    unittest.main()
