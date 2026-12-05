#!/usr/bin/env python3
"""Integrity and batch-recovery helper for Book Translator source corpora.

This helper complements scripts/book.py. It records and verifies a durable SHA-256
manifest for the preserved source and extracted artifacts, and can reconstruct the
complete extracted corpus from one verified source file without mutating translation
state.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import sys
import tempfile
import uuid
from collections.abc import Mapping
from pathlib import Path

import book
from workflow import (
    LoadedDocument,
    RepositoryError,
    SchemaError,
    SchemaKind,
    StorageError,
    WorkflowStateRepository,
    unit_id_for_chapter,
)
from workflow.schemas import SCHEMA_VERSION, parse_document
from workflow.source_cli import normalize_structural_errors
from workflow.source_coverage import coverage_integrity_errors


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_path(book_dir: Path) -> Path:
    return book_dir / "source-manifest.json"


def load_source_manifest_document(book_dir: Path) -> LoadedDocument | None:
    path = manifest_path(book_dir)
    if not path.is_file():
        return None
    try:
        return book.state_repository(book_dir).read(
            "source-manifest.json",
            SchemaKind.SOURCE_MANIFEST,
        )
    except (SchemaError, RepositoryError, StorageError) as exc:
        raise book.BookError(f"Invalid source-manifest.json: {exc}") from exc


def load_source_manifest(book_dir: Path) -> dict | None:
    document = load_source_manifest_document(book_dir)
    return document.data if document is not None else None


def write_source_manifest(
    book_dir: Path,
    data: dict,
    *,
    expected_version: str | None = None,
    create_only: bool = False,
) -> str:
    repository: WorkflowStateRepository = book.state_repository(book_dir)
    try:
        if expected_version is not None:
            return repository.write_if_version(
                "source-manifest.json",
                SchemaKind.SOURCE_MANIFEST,
                data,
                expected_version,
            )
        if create_only:
            return repository.create(
                "source-manifest.json",
                SchemaKind.SOURCE_MANIFEST,
                data,
            )

        if manifest_path(book_dir).is_file():
            current = repository.storage.read("source-manifest.json")
            return repository.write_if_version(
                "source-manifest.json",
                SchemaKind.SOURCE_MANIFEST,
                data,
                current.version,
            )
        return repository.create(
            "source-manifest.json",
            SchemaKind.SOURCE_MANIFEST,
            data,
        )
    except (SchemaError, RepositoryError, StorageError) as exc:
        raise book.BookError(f"Cannot write source-manifest.json: {exc}") from exc


def checked_source_rel(book_dir: Path, value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise book.BookError(f"Invalid extracted source path in progress.json: {value!r}")
    rel = Path(value)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or rel.parts[0] != "extracted":
        raise book.BookError(f"Source path must stay under extracted/: {value}")
    target = (book_dir / rel).resolve()
    extracted_root = (book_dir / "extracted").resolve()
    try:
        target.relative_to(extracted_root)
    except ValueError as exc:
        raise book.BookError(f"Source path escapes extracted/: {value}") from exc
    return rel


def source_file_path(book_dir: Path, metadata: dict) -> Path:
    source_file = metadata.get("source_file")
    if not isinstance(source_file, str) or not source_file or Path(source_file).name != source_file:
        raise book.BookError(f"Invalid metadata source_file: {source_file!r}")
    return book_dir / "source" / source_file


def normalized_expected_sha(value: str | None, label: str) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if not SHA256_RE.fullmatch(normalized):
        raise book.BookError(f"{label} must be a 64-character hexadecimal SHA-256 value")
    return normalized


def _explicit_source(metadata: Mapping[str, object]) -> Mapping[str, object] | None:
    source = metadata.get("source")
    return source if isinstance(source, Mapping) else None


def _assert_source_matches_metadata(source: Path, metadata: dict) -> tuple[str, int | None, str | None]:
    actual_sha = sha256_path(source)
    explicit = _explicit_source(metadata)
    if explicit is None:
        return actual_sha, None, None

    expected_filename = explicit.get("filename")
    original_filename = explicit.get("original_filename")
    allowed_names = {name for name in (expected_filename, original_filename) if isinstance(name, str)}
    if source.name not in allowed_names:
        raise book.BookError(
            f"Source filename mismatch: expected one of {sorted(allowed_names)!r}, got {source.name!r}"
        )
    expected_sha = normalized_expected_sha(
        explicit.get("sha256") if isinstance(explicit.get("sha256"), str) else None,
        "metadata source sha256",
    )
    if actual_sha != expected_sha:
        raise book.BookError(f"Source SHA-256 mismatch: expected {expected_sha}, got {actual_sha}")
    expected_size = explicit.get("size_bytes")
    actual_size = source.stat().st_size
    if actual_size != expected_size:
        raise book.BookError(f"Source size mismatch: expected {expected_size}, got {actual_size}")
    return actual_sha, int(expected_size), str(explicit.get("storage_mode"))


def _trusted_restore_identity(
    source: Path,
    metadata: dict,
    manifest: dict | None,
    argument_sha: str | None,
) -> tuple[str, str]:
    """Resolve and verify source identity before restore performs any write."""

    explicit = _explicit_source(metadata)
    if explicit is not None:
        expected_filename = explicit.get("filename")
        original_filename = explicit.get("original_filename")
        allowed_names = {name for name in (expected_filename, original_filename) if isinstance(name, str)}
        if source.name not in allowed_names:
            raise book.BookError(
                f"Source filename mismatch: expected one of {sorted(allowed_names)!r}, got {source.name!r}"
            )
        expected_sha = normalized_expected_sha(
            explicit.get("sha256") if isinstance(explicit.get("sha256"), str) else None,
            "metadata source sha256",
        )
        if argument_sha and argument_sha != expected_sha:
            raise book.BookError("--expected-sha256 disagrees with metadata source identity")

        actual_sha = sha256_path(source)
        if actual_sha != expected_sha:
            raise book.BookError(f"SHA-256 mismatch: expected {expected_sha}, got {actual_sha}")

        expected_size = explicit.get("size_bytes")
        actual_size = source.stat().st_size
        if actual_size != expected_size:
            raise book.BookError(f"Source size mismatch: expected {expected_size}, got {actual_size}")

        if manifest is not None:
            expected_manifest = {
                "source_file": metadata.get("source_file"),
                "source_format": metadata.get("source_format"),
                "source_storage_mode": explicit.get("storage_mode"),
                "source_size_bytes": expected_size,
                "source_sha256": expected_sha,
            }
            for key, value in expected_manifest.items():
                if manifest.get(key) != value:
                    raise book.BookError(
                        f"source-manifest.json {key} disagrees with metadata.json"
                    )
        return expected_sha or actual_sha, str(explicit.get("storage_mode"))

    manifest_sha = normalized_expected_sha(
        str(manifest.get("source_sha256")) if manifest and manifest.get("source_sha256") else None,
        "source-manifest.json source_sha256",
    )
    if manifest_sha and argument_sha and manifest_sha != argument_sha:
        raise book.BookError(
            "--expected-sha256 disagrees with source-manifest.json; refusing to choose between source identities"
        )
    expected_sha = manifest_sha or argument_sha
    if not expected_sha:
        raise book.BookError(
            "No trusted source SHA-256 is recorded. Supply --expected-sha256 from durable provenance before restoring."
        )
    actual_sha = sha256_path(source)
    if actual_sha != expected_sha:
        raise book.BookError(f"SHA-256 mismatch: expected {expected_sha}, got {actual_sha}")
    return expected_sha, "legacy_embedded"


def build_manifest(book_dir: Path, metadata: dict, progress: dict, source: Path) -> dict:
    chapters = progress.get("chapters")
    if not isinstance(chapters, list):
        raise book.BookError("progress.json must contain a chapters array")
    if not source.is_file():
        raise book.BookError(f"Source file does not exist: {source}")

    source_sha, source_size, storage_mode = _assert_source_matches_metadata(source, metadata)
    extracted: list[dict] = []
    for record in chapters:
        if not isinstance(record, dict):
            raise book.BookError("Every chapter entry must be an object")
        rel = checked_source_rel(book_dir, record.get("source_path"))
        path = book_dir / rel
        if not path.is_file():
            raise book.BookError(f"Cannot seal incomplete corpus; missing {rel.as_posix()}")
        extracted.append(
            {
                "unit_id": unit_id_for_chapter(record),
                "number": record.get("number"),
                "title": record.get("title"),
                "path": rel.as_posix(),
                "sha256": sha256_path(path),
            }
        )

    result = {
        "schema_version": SCHEMA_VERSION,
        "source_file": metadata.get("source_file"),
        "source_format": metadata.get("source_format"),
        "source_sha256": source_sha,
        "chapter_count": len(extracted),
        "extracted": extracted,
    }
    if storage_mode is not None:
        result["source_storage_mode"] = storage_mode
        result["source_size_bytes"] = source_size
    return result


def verify_manifest(book_dir: Path, metadata: dict, progress: dict, data: dict) -> dict:
    try:
        data = parse_document(SchemaKind.SOURCE_MANIFEST, data).data
    except SchemaError as exc:
        raise book.BookError(f"Invalid source-manifest.json: {exc}") from exc

    if data.get("source_file") != metadata.get("source_file"):
        raise book.BookError("source-manifest.json source_file disagrees with metadata.json")
    if data.get("source_format") != metadata.get("source_format"):
        raise book.BookError("source-manifest.json source_format disagrees with metadata.json")

    explicit = _explicit_source(metadata)
    if explicit is not None:
        expected_mode = explicit.get("storage_mode")
        expected_size = explicit.get("size_bytes")
        expected_metadata_sha = normalized_expected_sha(
            explicit.get("sha256") if isinstance(explicit.get("sha256"), str) else None,
            "metadata source sha256",
        )
        if data.get("source_storage_mode") != expected_mode:
            raise book.BookError("source-manifest.json source_storage_mode disagrees with metadata.json")
        if data.get("source_size_bytes") != expected_size:
            raise book.BookError("source-manifest.json source_size_bytes disagrees with metadata.json")
    else:
        expected_mode = "legacy_embedded"
        expected_size = None
        expected_metadata_sha = None

    chapters = progress.get("chapters")
    if not isinstance(chapters, list):
        raise book.BookError("progress.json must contain a chapters array")
    items = data.get("extracted")
    if not isinstance(items, list):
        raise book.BookError("source-manifest.json extracted must be an array")
    if data.get("chapter_count") != len(chapters) or len(items) != len(chapters):
        raise book.BookError(
            "source-manifest.json chapter_count/extracted entries disagree with progress.json"
        )

    expected_source_sha = normalized_expected_sha(
        data.get("source_sha256") if isinstance(data.get("source_sha256"), str) else None,
        "source-manifest.json source_sha256",
    )
    if not expected_source_sha:
        raise book.BookError("source-manifest.json source_sha256 is missing")
    if expected_metadata_sha is not None and expected_source_sha != expected_metadata_sha:
        raise book.BookError("source-manifest.json source_sha256 disagrees with metadata.json")

    source = source_file_path(book_dir, metadata)
    source_attached = source.is_file()
    if expected_mode in {"embedded", "legacy_embedded"} and not source_attached:
        raise book.BookError(f"Preserved source is missing: {source.relative_to(book_dir).as_posix()}")
    if source_attached:
        if expected_size is not None:
            actual_size = source.stat().st_size
            if actual_size != expected_size:
                raise book.BookError(
                    f"Preserved source size mismatch: expected {expected_size}, got {actual_size}"
                )
        actual_source_sha = sha256_path(source)
        if actual_source_sha != expected_source_sha:
            raise book.BookError(
                f"Preserved source hash mismatch: expected {expected_source_sha}, got {actual_source_sha}"
            )

    for record, item in zip(chapters, items):
        if not isinstance(record, dict):
            raise book.BookError("Every chapter entry must be an object")
        if not isinstance(item, dict):
            raise book.BookError("Every source-manifest.json extracted entry must be an object")

        rel = checked_source_rel(book_dir, record.get("source_path"))
        rel_text = rel.as_posix()
        if item.get("path") != rel_text:
            raise book.BookError(
                f"Manifest path mismatch for chapter {record.get('number')}: expected {rel_text}, got {item.get('path')!r}"
            )
        if item.get("unit_id") is not None and item.get("unit_id") != unit_id_for_chapter(record):
            raise book.BookError(f"Manifest unit identity mismatch for {rel_text}")
        if item.get("number") != record.get("number"):
            raise book.BookError(f"Manifest chapter number mismatch for {rel_text}")
        if item.get("title") != record.get("title"):
            raise book.BookError(f"Manifest chapter title mismatch for {rel_text}")

        expected_sha = normalized_expected_sha(
            item.get("sha256") if isinstance(item.get("sha256"), str) else None,
            f"manifest hash for {rel_text}",
        )
        if not expected_sha:
            raise book.BookError(f"Manifest hash is missing for {rel_text}")

        path = book_dir / rel
        if not path.is_file():
            raise book.BookError(f"Extracted artifact is missing: {rel_text}")
        actual_sha = sha256_path(path)
        if actual_sha != expected_sha:
            raise book.BookError(
                f"Extracted artifact hash mismatch for {rel_text}: expected {expected_sha}, got {actual_sha}"
            )

    return {
        "state": "verified",
        "storage_mode": expected_mode,
        "source_file": metadata.get("source_file"),
        "source_sha256": expected_source_sha,
        "source_size_bytes": expected_size,
        "source_attached": source_attached,
        "chapter_count": len(items),
    }


def seal_command(args: argparse.Namespace) -> int:
    book_dir, metadata, progress = book.load_book(args.slug)
    errors, _ = book.validate_book(args.slug)
    errors = normalize_structural_errors(book_dir, metadata, errors)
    if errors:
        raise book.BookError("Cannot seal invalid book structure:\n- " + "\n- ".join(errors))

    source = source_file_path(book_dir, metadata)
    if not source.is_file():
        raise book.BookError(
            f"Cannot seal without the exact source binary: {source.relative_to(book_dir).as_posix()}"
        )
    data = build_manifest(book_dir, metadata, progress, source)
    write_source_manifest(book_dir, data)
    print(
        f"Sealed source corpus for books/{args.slug}: "
        f"{data['chapter_count']} extracted artifact(s), SHA-256 {data['source_sha256']}"
    )
    return 0


def verify_command(args: argparse.Namespace) -> int:
    book_dir, metadata, progress = book.load_book(args.slug)
    errors, _ = book.validate_book(args.slug)
    errors = normalize_structural_errors(book_dir, metadata, errors)
    if errors:
        raise book.BookError("Cannot verify invalid book structure:\n- " + "\n- ".join(errors))

    data = load_source_manifest(book_dir)
    if data is None:
        raise book.BookError("source-manifest.json is missing; seal the corpus before verification")

    verified = verify_manifest(book_dir, metadata, progress, data)
    coverage_errors = coverage_integrity_errors(book_dir, metadata, progress)
    if coverage_errors:
        raise book.BookError(
            "Cannot verify EPUB source coverage:\n- " + "\n- ".join(coverage_errors)
        )
    print(
        f"Verified source corpus for books/{args.slug}: "
        f"{verified['chapter_count']} extracted artifact(s), SHA-256 {verified['source_sha256']}"
    )
    return 0


def restore_command(args: argparse.Namespace) -> int:
    source = Path(args.source).expanduser().resolve()
    if not source.is_file():
        raise book.BookError(f"Source file does not exist: {source}")

    book_dir, metadata, progress = book.load_book(args.slug)
    source_format = book.detect_format(source)
    expected_format = metadata.get("source_format")
    if expected_format and source_format != expected_format:
        raise book.BookError(
            f"Source format mismatch: supplied {source_format}, metadata expects {expected_format}"
        )

    existing_document = load_source_manifest_document(book_dir)
    existing_manifest = existing_document.data if existing_document is not None else None
    argument_sha = normalized_expected_sha(args.expected_sha256, "--expected-sha256")
    expected_sha, restore_mode = _trusted_restore_identity(
        source,
        metadata,
        existing_manifest,
        argument_sha,
    )

    extracted_chapters, _ = book.extract_chapters(source, source_format)
    records = progress.get("chapters")
    if not isinstance(records, list):
        raise book.BookError("progress.json must contain a chapters array")
    if len(extracted_chapters) != len(records):
        raise book.BookError(
            f"Source chapter count mismatch: source yields {len(extracted_chapters)}, progress expects {len(records)}"
        )

    recorded_hashes: dict[str, str] = {}
    if existing_manifest:
        items = existing_manifest.get("extracted")
        if not isinstance(items, list):
            raise book.BookError("source-manifest.json extracted must be an array")
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("path"), str) and isinstance(item.get("sha256"), str):
                recorded_hashes[item["path"]] = normalized_expected_sha(
                    item["sha256"],
                    f"manifest hash for {item['path']}",
                ) or ""

    with tempfile.TemporaryDirectory(prefix=".corpus-restore-", dir=book_dir) as temp_dir_name:
        temp_dir = Path(temp_dir_name)
        staged_extracted = temp_dir / "extracted"
        staged_extracted.mkdir(parents=True)
        manifest_items: list[dict] = []

        for record, chapter in zip(records, extracted_chapters):
            if not isinstance(record, dict):
                raise book.BookError("Every chapter entry must be an object")
            expected_title = record.get("title")
            if expected_title != chapter.title:
                raise book.BookError(
                    f"Chapter {record.get('number')} title mismatch: progress has {expected_title!r}, source has {chapter.title!r}"
                )
            rel = checked_source_rel(book_dir, record.get("source_path"))
            relative_inside_extracted = Path(*rel.parts[1:])
            staged_path = staged_extracted / relative_inside_extracted
            staged_path.parent.mkdir(parents=True, exist_ok=True)
            if source_format == "epub":
                # Restore exactly the bytes sealed by EPUB coverage during import.
                staged_path.write_bytes(chapter.content.encode("utf-8"))
            else:
                staged_path.write_text(chapter.content, encoding="utf-8")
            artifact_sha = sha256_path(staged_path)
            recorded = recorded_hashes.get(rel.as_posix())
            if recorded and artifact_sha != recorded:
                raise book.BookError(
                    f"Extracted artifact hash mismatch for {rel.as_posix()}: expected {recorded}, got {artifact_sha}"
                )
            manifest_items.append(
                {
                    "unit_id": unit_id_for_chapter(record),
                    "number": record.get("number"),
                    "title": record.get("title"),
                    "path": rel.as_posix(),
                    "sha256": artifact_sha,
                }
            )

        new_manifest = {
            "schema_version": SCHEMA_VERSION,
            "source_file": metadata.get("source_file"),
            "source_format": source_format,
            "source_sha256": expected_sha,
            "chapter_count": len(manifest_items),
            "extracted": manifest_items,
        }
        explicit = _explicit_source(metadata)
        if explicit is not None:
            new_manifest["source_storage_mode"] = explicit.get("storage_mode")
            new_manifest["source_size_bytes"] = explicit.get("size_bytes")
        try:
            new_manifest = parse_document(SchemaKind.SOURCE_MANIFEST, new_manifest).data
        except SchemaError as exc:
            raise book.BookError(f"Cannot construct valid source-manifest.json: {exc}") from exc

        stored_source = source_file_path(book_dir, metadata)
        staged_source: Path | None = None
        if restore_mode != "private_external":
            stored_source.parent.mkdir(parents=True, exist_ok=True)
            staged_source = stored_source.with_name(f".{stored_source.name}.{uuid.uuid4().hex}.tmp")
            shutil.copy2(source, staged_source)

        extracted_dir = book_dir / "extracted"
        backup_dir = book_dir / f".extracted-backup-{uuid.uuid4().hex}"
        had_existing = extracted_dir.exists()
        if had_existing:
            os.replace(extracted_dir, backup_dir)
        try:
            os.replace(staged_extracted, extracted_dir)
            if staged_source is not None:
                os.replace(staged_source, stored_source)
            write_source_manifest(
                book_dir,
                new_manifest,
                expected_version=existing_document.version if existing_document is not None else None,
                create_only=existing_document is None,
            )
        except Exception:
            if extracted_dir.exists():
                shutil.rmtree(extracted_dir, ignore_errors=True)
            if had_existing and backup_dir.exists():
                os.replace(backup_dir, extracted_dir)
            if staged_source is not None and staged_source.exists():
                staged_source.unlink()
            raise
        else:
            if backup_dir.exists():
                shutil.rmtree(backup_dir)

    errors, _ = book.validate_book(args.slug)
    errors = normalize_structural_errors(book_dir, metadata, errors)
    if errors:
        raise book.BookError("Restored corpus but book validation still fails:\n- " + "\n- ".join(errors))
    verify_manifest(book_dir, metadata, progress, new_manifest)

    print(
        f"Restored complete source corpus for books/{args.slug}: "
        f"{len(records)} extracted artifact(s), SHA-256 {expected_sha}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Book Translator source-corpus integrity helper.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    seal = subparsers.add_parser(
        "seal",
        help="Record SHA-256 identity for the preserved source and every extracted artifact.",
    )
    seal.add_argument("slug", help="Book slug under books/.")
    seal.set_defaults(func=seal_command)

    verify = subparsers.add_parser(
        "verify",
        help="Verify the preserved source and every extracted artifact against source-manifest.json.",
    )
    verify.add_argument("slug", help="Book slug under books/.")
    verify.set_defaults(func=verify_command)

    restore = subparsers.add_parser(
        "restore",
        help="Rebuild the complete extracted corpus from one verified source file.",
    )
    restore.add_argument("slug", help="Book slug under books/.")
    restore.add_argument("source", help="Path to the original source file.")
    restore.add_argument(
        "--expected-sha256",
        help="Trusted SHA-256 for legacy workspaces without source-manifest.json.",
    )
    restore.set_defaults(func=restore_command)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command in {"seal", "restore"}:
            book.require_compatible_workflow_revision(args.slug)
        return args.func(args)
    except book.BookError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())