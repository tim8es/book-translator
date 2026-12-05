# Opt-in PDF/Markdown assets for standard EPUB

`pdf_markdown_assets_v1` is a packaging-only profile for a sealed PDF or
PDF-derived Markdown corpus. It is disabled by default. It does not extract,
translate, review, finalize, upgrade a book, change Auto, or invoke the
original-XHTML renderer. Existing review/corpus requirements remain mandatory.

Use a deliberately prepared local manifest relative to the selected book:

```sh
python scripts/book.py build sample --format epub --layout-manifest layout.json
python scripts/book.py build-status sample --format epub --layout-manifest layout.json --json
```

Omitting the option uses the existing renderer and identity. The same explicit
manifest is required for matching build-status. A changed valid manifest or
changed valid asset binding changes the fingerprint; a missing, unsafe or
stale input fails closed. The output manifest includes the profile, manifest
SHA-256 and per-asset SHA-256. The standard preview option still has its
existing semantics; this profile is not a review bypass.

## Manifest v1

Strict JSON object, no extra fields or duplicate keys:

- `mode`: exactly `pdf_markdown_assets_v1`.
- `modified`: required explicit timestamp of the approved edition or validation,
  in canonical ISO 8601 UTC seconds form `YYYY-MM-DDTHH:MM:SSZ` (for example,
  `2024-02-29T12:34:56Z`, synthetic only). Invalid dates, offsets, fractions,
  and missing values are rejected. Supply the confirmed timestamp when
  preparing the manifest; the builder never chooses the current time.
  The exact value is included in the build identity and output manifest's
  `layout.modified`, and rendered as exactly one package-level
  `<meta property="dcterms:modified">…</meta>` in OPF metadata.
  Changing the timestamp invalidates the previous build fingerprint.
  Existing draft opt-in manifests need this explicit field before reuse;
  default builds and original-XHTML preservation are unaffected.
- `workflow_revision`, `source_revision_id`, `source_sha256`: exact active
  workflow and canonical source identity.
- `pdf`: object with `path` and `sha256`. For a canonical PDF the SHA must
  equal its sealed source identity; path may be null for an external PDF.
  For PDF-derived Markdown, a local PDF path and matching hash are required
  in addition to the canonical Markdown identity. The manifest is a human
  approved binding, not a proof that the Markdown is a complete PDF extraction.
- `units`: all units in progress order; each has `unit_id`,
  `source_sha256`, `translation_sha256`, `scene_count`. Hashes refer to exact
  extracted and translated Markdown bytes, and count is the number of
  standalone scene markers in each: exactly `***` or `<!-- bt-scene-break -->`
  (surrounding whitespace allowed), outside fenced code. Both spellings share
  the same one-based ordinal sequence; inline stars and other spellings do not count.
- `assets`: objects with unique `id`, `path`, `media_type` (only
  `image/jpeg`), `size_bytes`, `sha256`. Paths are relative to the book;
  traversal, absolute paths and symlink components are rejected. JPEG
  frame dimensions and signatures are checked; this is not full decoding.
  Each asset is limited to 32 MiB and the manifest to 1 MiB.
- `placements`: objects with `kind`, `unit_id`, `asset_id`, `alt`.
  Cover/title are single leading images in distinct existing units. The
  cover must use the existing metadata cover path and keeps its single
  OPF cover-image resource. Title has nonempty approved alternative text.
  Scene-divider adds a one-based `marker` within a unit, replaces only that
  standalone marker, and may reuse a JPEG. Unmapped markers retain their
  existing renderer appearance: the workflow comment renders as a horizontal
  rule, while literal `***` follows the ordinary Markdown rendering. No new text units, credit paragraphs, or
  arbitrary XHTML/CSS are accepted; meaningful credit content needs separate
  literary approval, not a packaging rewrite.
- `targets`: object mapping each actually used reserved fragment without
  leading # to its exact stable unit ID, e.g.
  `{"bt-unit-chapter-000007":"chapter-000007"}`.
  The accepted Markdown contains ordinary links such as
  `[Destination](#bt-unit-chapter-000007)`. The builder generates the anchor
  at the start of the declared unit if no matching anchor exists, then uses
  the existing cross-document resolver. Missing, duplicate, unused or
  mismatched reserved bindings fail closed; no labels are inferred or
  rewritten. Other supported links retain their ordinary behavior.

The standard spine and system nav keep their original unit order/count.
Package assets use deterministic names and unchanged bytes; renderer-owned CSS
keeps images proportionate. This is not a ZIP postprocessor. No accepted
Markdown is modified. Any new or updated manifest must be explicitly supplied
after separate approval of its bindings.

## Regression coverage

```sh
python -m unittest discover -s tests -p 'test_workflow_epub*.py' -v
python -m unittest discover -s tests -p 'test_epub_preserve_layout.py' -v
python -m unittest discover -s tests -v
```

Synthetic tests exercise repeated scene images, stable IDs distinct from unit
numbers, default-off, exact package bytes and text, rejected paths and stale
hashes, and final review gating. External EPUBCheck and reader acceptance are
separate from structural checks and require an independently authorized
delivery trial.
