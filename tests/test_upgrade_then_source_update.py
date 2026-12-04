"""End-to-end regression: workflow upgrade followed by source update."""

import hashlib
import json
import subprocess
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

import test_source_revisions as fixtures

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1] / "scripts")
)

from workflow.upgrade_evidence import (
    BRIDGE_PATH, EvidenceUpgradeError, UpgradeEvidenceRead, fingerprint,
)

OLD = "a" * 40
NEW = "b" * 40

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))

def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

class UpgradeEvidenceReadTests(unittest.TestCase):
    def test_one_verification_per_batch_and_no_reuse_for_other_state(self):
        storage = object()
        metadata = {"book_slug": "synthetic"}

        with patch("workflow.upgrade_evidence._read_upgrade_bridge", return_value=(None, None)) as check:
            batch = UpgradeEvidenceRead(storage, metadata)
            self.assertEqual(batch.read(storage, metadata), (None, None))
            self.assertEqual(batch.read(storage, metadata), (None, None))
            check.assert_called_once_with(storage, metadata)
            with self.assertRaises(EvidenceUpgradeError):
                batch.read(storage, dict(metadata))

        with patch("workflow.upgrade_evidence._read_upgrade_bridge",
                   side_effect=EvidenceUpgradeError("synthetic archive mismatch")) as check:
            batch = UpgradeEvidenceRead(storage, metadata)
            for _ in range(2):
                with self.assertRaisesRegex(EvidenceUpgradeError, "synthetic archive mismatch"):
                    batch.read(storage, metadata)
            check.assert_called_once_with(storage, metadata)


class UpgradeThenSourceUpdateTests(
    fixtures.SourceRevisionWorkflowTests
):
    def git(self, *args):
        return subprocess.check_output(
            ["git", *args],
            cwd=self.repo,
            text=True,
        ).strip()

    def pin_installation(self, revision):
        path = self.repo / ".book-translator-install.json"
        data = read_json(path)
        data["requested_ref"] = revision
        data["resolved_revision"] = revision
        write_json(path, data)

    def verify_corpus(self):
        result = subprocess.run(
            [
                sys.executable,
                str(self.repo / "scripts" / "corpus.py"),
                "verify",
                "sample",
            ],
            cwd=self.repo,
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            result.returncode,
            0,
            result.stdout + result.stderr,
        )

    def test_upgrade_then_update_source_preserves_reviewed(self):
        # 1. Create a synthetic book under a simulated old pin.
        self.pin_installation(OLD)
        book = self.initialize()

        # Real canonical claim / acceptance / review operations.
        self.translate_and_review(1)
        self.translate_and_review(2)

        metadata_path = book / "metadata.json"
        progress_path = book / "progress.json"
        ledger_path = book / "review-ledger.json"

        metadata = read_json(metadata_path)
        before = read_json(progress_path)
        ledger = read_json(ledger_path)

        self.assertEqual(
            metadata["workflow"]["resolved_revision"], OLD
        )

        self.run_cli("validate", "sample")
        self.verify_corpus()

        original_progress = progress_path.read_bytes()
        original_ledger = ledger_path.read_bytes()

        artifacts = {}
        for chapter in before["chapters"]:
            for key in ("source_path", "translation_path"):
                path = book / chapter[key]
                artifacts[path] = sha256(path)

        # 2. Real local Git baseline, exclusively synthetic files.
        self.git("init", "-q")
        self.git("add", "books/sample")
        self.git(
            "-c", "user.name=Regression Test",
            "-c", "user.email=regression@example.invalid",
            "commit", "-qm", "Synthetic pre-upgrade baseline",
        )

        baseline = self.git("rev-parse", "HEAD")

        entries = []
        for chapter in before["chapters"]:
            unit_id = chapter["unit_id"]
            acceptance = chapter["translation_acceptance"]

            record = [
                r for r in ledger["records"]
                if r["unit_id"] == unit_id
            ][-1]

            self.assertEqual(record["outcome"], "PASS")
            self.assertEqual(record["workflow_revision"], OLD)

            source_hash = sha256(book / chapter["source_path"])
            target_hash = sha256(book / chapter["translation_path"])

            self.assertEqual(
                acceptance["source_sha256"], source_hash
            )
            self.assertEqual(
                acceptance["translation_sha256"], target_hash
            )
            self.assertEqual(record["source_sha256"], source_hash)
            self.assertEqual(
                record["translation_sha256"], target_hash
            )

            entries.append({
                "unit_id": unit_id,
                "source_sha256": source_hash,
                "translation_sha256": target_hash,
                "acceptance_fingerprint": fingerprint(acceptance),
                "pass_record_id": record["record_id"],
                "pass_record_fingerprint": fingerprint(record),
            })

        # 3. Explicit upgrade with canonical evidence bridge.
        bridge = {
            "schema_version": 1,
            "kind": (
                "adopt-unchanged-historical-translation-and-review"
            ),
            "book_slug": "sample",
            "source_workflow_revision": OLD,
            "target_workflow_revision": NEW,
            "source_book_sha256": metadata["source"]["sha256"],
            "pre_upgrade_commit": baseline,
            "pre_upgrade_progress_blob_sha": self.git(
                "rev-parse",
                "HEAD:books/sample/progress.json",
            ),
            "pre_upgrade_review_ledger_blob_sha": self.git(
                "rev-parse",
                "HEAD:books/sample/review-ledger.json",
            ),
            "entries": entries,
        }

        write_json(book / BRIDGE_PATH, bridge)

        metadata["workflow"]["requested_ref"] = NEW
        metadata["workflow"]["resolved_revision"] = NEW
        write_json(metadata_path, metadata)
        self.pin_installation(NEW)

        # Upgrade itself must preserve original evidence.
        self.run_cli("validate", "sample")
        self.verify_corpus()

        reviews = json.loads(
            self.run_cli("reviews", "sample", "--json").stdout
        )
        self.assertEqual(
            {
                item["chapter_number"]: item["state"]
                for item in reviews["reviews"]
            },
            {1: "pass", 2: "pass"},
        )

        self.assertEqual(
            progress_path.read_bytes(), original_progress
        )
        self.assertEqual(
            ledger_path.read_bytes(), original_ledger
        )

        # 4. Update the source through the canonical CLI.
        updated = self.make_source(
            "book-v2.md",
            [
                ("One", "Alpha."),
                ("New", "Gamma."),
                ("Two", "Beta."),
            ],
        )

        result = subprocess.run(
            [
                sys.executable,
                str(self.repo / "scripts" / "book.py"),
                "update-source",
                "sample",
                str(updated),
                "--json",
            ],
            cwd=self.repo,
            capture_output=True,
            text=True,
        )

        # These invariants must hold even if promotion fails.
        self.assertEqual(
            ledger_path.read_bytes(),
            original_ledger,
            "Historical review ledger was modified",
        )

        for path, expected in artifacts.items():
            self.assertEqual(
                sha256(path),
                expected,
                f"Original artifact changed: {path}",
            )

        self.assertEqual(
            result.returncode,
            0,
            "Canonical update-source failed:\n"
            + result.stdout
            + result.stderr,
        )

        payload = json.loads(result.stdout)
        self.assertEqual(payload["state"], "promoted")
        self.assertEqual(payload["revision_id"], "source-000002")
        self.assertEqual(
            payload["delta"],
            {
                "unchanged": 2,
                "changed": 0,
                "new": 1,
                "deleted": 0,
            },
        )

        # 5. Verify lifecycle and stable identities.
        after = read_json(progress_path)
        first, new, last = after["chapters"]

        self.assertEqual(
            [c["number"] for c in after["chapters"]],
            [1, 2, 3],
        )

        for old, current in zip(
            before["chapters"], (first, last)
        ):
            for field in (
                "unit_id",
                "source_path",
                "translation_path",
                "translation_acceptance",
            ):
                self.assertEqual(current[field], old[field])

            self.assertEqual(current["status"], "reviewed")

        self.assertEqual(new["unit_id"], "chapter-000003")
        self.assertEqual(new["title"], "New")
        self.assertEqual(new["status"], "extracted")
        self.assertNotIn("translation_acceptance", new)
        self.assertFalse(
            (book / new["translation_path"]).exists()
        )

        self.assertFalse(
            any(
                r["unit_id"] == new["unit_id"]
                for r in read_json(ledger_path)["records"]
            )
        )

        current_metadata = read_json(metadata_path)

        self.assertEqual(
            current_metadata["workflow"]["resolved_revision"],
            NEW,
        )
        self.assertEqual(
            current_metadata["source"]["revision_id"],
            "source-000002",
        )
        self.assertEqual(
            current_metadata["source"]["sha256"],
            sha256(updated),
        )

        # 6. Actual review validity, not merely status labels.
        reviews = json.loads(
            self.run_cli("reviews", "sample", "--json").stdout
        )

        states = {
            item["chapter_number"]: item["state"]
            for item in reviews["reviews"]
        }

        self.assertEqual(states[1], "pass")
        self.assertEqual(states[3], "pass")
        self.assertNotEqual(states.get(2), "pass")

        self.run_cli("validate", "sample")
        self.verify_corpus()

        self.run_cli(
            "source-revisions", "sample", "--verify", "--json"
        )


        # The history is only reusable while the original archive is present
        # and intact. A damaged archive must never promote a stale review.
        catalog = read_json(book / "source-revisions.json")
        old_entry = next(r for r in catalog["revisions"]
                         if r["revision_id"] == "source-000001")
        old_snapshot = read_json(book / old_entry["snapshot_path"])
        archive = book / old_snapshot["units"][0]["staged_path"]
        archive.write_bytes(archive.read_bytes() + b"tampered\n")
        result = subprocess.run(
            [sys.executable, str(self.repo / "scripts" / "book.py"),
             "reviews", "sample", "--json"], cwd=self.repo,
            capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("workflow upgrade source identity is stale", result.stderr)
        self.assertEqual(ledger_path.read_bytes(), original_ledger)
