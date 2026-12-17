#!/usr/bin/env python3
"""Execute a durable, allowlisted Chat request against its pinned Book Translator engine.

The queue lives in the *book* repository. GitHub Actions is the only writer for
chat-results; each result and its book changes are pushed in ONE Git commit.
A rejected push is replayed only after a fresh checkout and full validation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HEX32 = re.compile(r"^[0-9a-f]{32}$")
SHA40 = re.compile(r"^[0-9a-f]{40}$")
SLUG = re.compile(r"[^\W_][\w-]{0,99}\Z")
SESSION = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$")
OPERATIONS = {"claim", "renew-claim", "release", "accept-translation",
              "review-record", "accept-review", "cleanup-claims",
              "defer-review", "pause-auto", "resume-auto",
              "proposal-submit", "proposal-reconcile", "draft-save"}
REQUESTS = Path(".chat-ops/requests")
RESULTS = Path(".chat-ops/results")


class RequestError(ValueError):
    """Refuse malformed or stale operations without touching book state."""


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise RequestError(reason)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def strict_json(path: Path) -> dict:
    def pairs(items):
        output = {}
        for key, value in items:
            if key in output:
                raise RequestError("duplicate JSON key")
            output[key] = value
        return output
    try:
        obj = json.loads(path.read_text("utf-8"), object_pairs_hook=pairs)
    except (ValueError, UnicodeError, OSError) as exc:
        raise RequestError("invalid request JSON") from exc
    require(type(obj) is dict, "request must be a JSON object")
    return obj


def validate(raw: dict, file_id: str) -> dict:
    require(type(raw) is dict, "request must be an object")
    common = {"schema_version", "request_id", "book_slug", "workflow_revision",
              "operation", "chapter", "session_id"}
    require(raw.get("schema_version") == 1 and type(raw.get("schema_version")) is int,
            "unsupported request schema")
    require(raw.get("request_id") == file_id and HEX32.fullmatch(file_id) is not None,
            "request id does not match immutable filename")
    require(isinstance(raw.get("book_slug"), str) and
            SLUG.fullmatch(raw["book_slug"]) is not None, "unsafe book slug")
    require(isinstance(raw.get("workflow_revision"), str) and
            SHA40.fullmatch(raw["workflow_revision"]) is not None, "invalid workflow revision")
    op = raw.get("operation")
    require(op in OPERATIONS if isinstance(op, str) else False, "operation not allowed")
    require(isinstance(raw.get("session_id"), str) and
            SESSION.fullmatch(raw["session_id"]) is not None, "unsafe session id")
    require(type(raw.get("chapter")) is int and 1 <= raw["chapter"] <= 100000,
            "chapter must be a positive integer")
    extras = {
        "claim": {"role", "base_commit", "shared_state"},
        "renew-claim": set(),
        "release": set(),
        "accept-translation": {"translation", "translation_sha256",
                               "source_sha256", "claim_sha256"},
        "review-record": {"outcome", "quality_report", "source_sha256",
                          "translation_sha256", "claim_sha256"},
        "proposal-submit": {"role", "target", "suggestion", "rationale",
                            "source_sha256", "translation_sha256", "claim_sha256"},
        "proposal-reconcile": {"proposal_id", "decision", "reason"},
        "draft-save": {"source_block_start", "source_block_sha256", "translation",
                       "translation_sha256", "source_sha256", "claim_sha256"},
        "accept-review": set(),
        "cleanup-claims": set(),
        "defer-review": {"reason"},
        "pause-auto": set(),
        "resume-auto": set(),
    }[op]
    require(set(raw) == common | extras if op in {"accept-translation", "review-record", "proposal-submit", "draft-save"}
            else set(raw).issuperset(common) and set(raw).issubset(common | extras),
            "missing or unexpected request fields")
    if op == "proposal-submit":
        require(raw["role"] in {"translator", "reviewer"}, "invalid proposal role")
        require(raw["target"] in {"glossary", "style_guide"}, "invalid proposal target")
        for field, limit in (("suggestion", 200000), ("rationale", 16000)):
            value = raw[field]
            require(isinstance(value, str) and value.strip() and
                    len(value.encode("utf-8")) <= limit, "invalid proposal " + field)
    if op == "proposal-reconcile":
        require(isinstance(raw.get("proposal_id"), str) and
                HEX32.fullmatch(raw["proposal_id"]) is not None, "invalid proposal id")
        require(raw.get("decision") in {"accept", "reject"}, "invalid proposal decision")
        if raw["decision"] == "accept":
            require("reason" not in raw, "accepted proposal cannot include reason")
        else:
            reason = raw.get("reason")
            require(isinstance(reason, str) and reason.strip() and
                    len(reason.encode("utf-8")) <= 16000, "rejection requires reason")
    if op == "defer-review":
        require(raw.get("reason") in {
            "correction-limit", "review-round-limit", "model-anchor-retries",
            "operator-attention",
        } if isinstance(raw.get("reason"), str) else False,
                "invalid or missing defer reason")
    if op == "claim":
        require(raw.get("role") in {"translator", "reviewer"}, "invalid claim role")
        if "base_commit" in raw:
            require(isinstance(raw["base_commit"], str) and
                    SHA40.fullmatch(raw["base_commit"]) is not None, "invalid base commit")
        if "shared_state" in raw:
            pair = raw["shared_state"]
            require(type(pair) is dict and set(pair) == {"glossary", "style_guide"} and
                    all(isinstance(v, str) and SHA40.fullmatch(v) for v in pair.values()),
                    "shared_state must contain Git blob SHAs")
            require("base_commit" in raw, "shared snapshot requires base commit")
    if op == "draft-save":
        try:
            encoded_draft = raw["translation"].encode("utf-8") if isinstance(raw["translation"], str) else b""
        except UnicodeError:
            raise RequestError("draft is not valid UTF-8") from None
        require(0 < len(encoded_draft) <= 65536 and raw["translation"].strip(),
                "invalid draft size")
        require(sha256(encoded_draft) == raw["translation_sha256"],
                "translation SHA-256 mismatch")
    if op == "accept-translation":
        require(isinstance(raw["translation"], str) and
                0 < len(raw["translation"].encode("utf-8")) <= 300000 and
                raw["translation"].strip(), "invalid translation size")
        require(sha256(raw["translation"].encode("utf-8")) ==
                raw["translation_sha256"], "translation SHA-256 mismatch")
    if op == "review-record":
        require(raw["outcome"] in {"PASS", "CORRECTIONS_REQUIRED"}, "invalid outcome")
        require(type(raw["quality_report"]) is dict, "quality report is required")
        require(len(json.dumps(raw["quality_report"]).encode("utf-8")) <= 32768,
                "quality report exceeds 32 KiB")
    if op == "draft-save":
        require(type(raw["source_block_start"]) is int and raw["source_block_start"] >= 0,
                "invalid source block offset")
        digest = raw["source_block_sha256"]
        require(isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest),
                "invalid source block SHA-256")
    if op in {"accept-translation", "review-record", "proposal-submit", "draft-save"}:
        for name in ("source_sha256", "claim_sha256"):
            require(isinstance(raw[name], str) and re.fullmatch(r"[0-9a-f]{64}", raw[name]),
                    "invalid " + name)
    if op in {"review-record", "proposal-submit"}:
        require(isinstance(raw["translation_sha256"], str) and
                re.fullmatch(r"[0-9a-f]{64}", raw["translation_sha256"]),
                "invalid translation SHA-256")
    return raw


def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args],
                          text=True, capture_output=True, check=check)


def cli(root: Path, script: str, *args: str) -> dict:
    if script not in {"book.py", "corpus.py"}:
        raise RequestError("unsupported canonical CLI script")
    active = _ACTIVE_PINNED_RUNTIME
    if active is None:
        # Synthetic unit fixtures may patch pinned_engine/cli without checkout.
        cmd = [sys.executable, str(root / "scripts" / script), *map(str, args)]
    else:
        pinned, revision, bound_root = active
        require(root.resolve() == bound_root, "pinned runtime belongs to another book-state checkout")
        command = Path(__file__).resolve().with_name("pinned_cli.py")
        cmd = [sys.executable, str(command), "--engine", str(pinned),
               "--state", str(root), "--revision", revision,
               script.removesuffix(".py"), *map(str, args)]
    result = subprocess.run(cmd, cwd=root, text=True, capture_output=True)
    if result.returncode:
        raise RequestError("canonical command failed: " +
                           (result.stderr or result.stdout).strip()[-1000:])
    output = result.stdout.strip()
    try:
        return json.loads(output) if output.startswith("{") else {"message": output[-700:]}
    except ValueError:
        raise RequestError("canonical command returned invalid JSON") from None


def proposal_cli(root: Path, request: dict) -> dict:
    """Invoke the book-pinned ProposalManager in a fresh isolated process."""
    active = _ACTIVE_PINNED_RUNTIME
    require(active is not None, "proposal operation requires a pinned runtime")
    pinned, revision, bound_root = active
    require(root.resolve() == bound_root, "pinned runtime belongs to another book-state checkout")
    with tempfile.TemporaryDirectory() as temp:
        payload = Path(temp) / "proposal-request.json"
        payload.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        command = Path(__file__).resolve().with_name("pinned_cli.py")
        result = subprocess.run(
            [sys.executable, str(command), "--engine", str(pinned),
             "--state", str(root), "--revision", revision, "proposal", str(payload)],
            cwd=root, text=True, capture_output=True)
        if result.returncode:
            # Errors in proposal handling must not echo the literary payload.
            raise RequestError("canonical proposal command failed")
        try:
            output = json.loads(result.stdout)
            require(type(output) is dict, "invalid proposal receipt")
            return output
        except ValueError:
            raise RequestError("canonical proposal command returned invalid JSON") from None


def expected_book(root: Path, request: dict) -> tuple[Path, dict]:
    book = root / "books" / request["book_slug"]
    require(book.is_dir() and not book.is_symlink(), "book workspace is absent")
    metadata = strict_json(book / "metadata.json")
    workflow = metadata.get("workflow", {})
    require(type(workflow) is dict and
            workflow.get("resolved_revision") == request["workflow_revision"],
            "book workflow revision differs from request")
    return book, metadata


_PINNED_ENGINE_CACHE: dict[tuple[str, str], tuple[tempfile.TemporaryDirectory, Path]] = {}
_ACTIVE_PINNED_RUNTIME: tuple[Path, str, Path] | None = None


def pinned_engine(root: Path, engine: Path, revision: str) -> Path:
    """Prepare the book's exact public workflow without modifying state code.

    The ChatOps executor itself may have a newer, separately locked version;
    never check out an old literary workflow over the code that's currently
    running. A temporary clone is reused by this process for the same book pin.
    """
    global _ACTIVE_PINNED_RUNTIME
    helpers = str(Path(__file__).resolve().parent)
    if helpers not in sys.path:
        sys.path.insert(0, helpers)
    from pinned_runtime import prepare, git_head
    root = root.resolve(strict=True)
    engine = engine.resolve(strict=True)
    if not SHA40.fullmatch(revision):
        raise RequestError("invalid book workflow revision")
    key = (str(root), revision)
    if key in _PINNED_ENGINE_CACHE:
        pinned = _PINNED_ENGINE_CACHE[key][1]
    elif git_head(engine) == revision:
        pinned = engine  # isolated fixture or exact book pin; no clone required
    else:
        temp = tempfile.TemporaryDirectory(prefix="chat-pinned-workflow-")
        pinned = Path(temp.name) / "public-engine"
        clone = subprocess.run(
            ["git", "clone", "--quiet", "https://github.com/tim8es/book-translator.git",
             str(pinned)], capture_output=True, text=True, timeout=180)
        if clone.returncode:
            temp.cleanup()
            raise RequestError("cannot fetch book-pinned public workflow")
        checkout = subprocess.run(
            ["git", "-C", str(pinned), "checkout", "--quiet", "--detach", revision],
            capture_output=True, text=True, timeout=50)
        if checkout.returncode:
            temp.cleanup()
            raise RequestError("book-pinned public workflow revision is unavailable")
        _PINNED_ENGINE_CACHE[key] = (temp, pinned)
    try:
        prepare(pinned, root, revision)
    except (OSError, ValueError, RuntimeError) as exc:
        _ACTIVE_PINNED_RUNTIME = None
        raise RequestError("cannot prepare isolated book-pinned workflow: " + str(exc)) from exc
    _ACTIVE_PINNED_RUNTIME = (pinned, revision, root)
    return pinned

def chapter_and_claim(book: Path, request: dict, *, role: str) -> dict:
    progress = strict_json(book / "progress.json")
    chapter = next((x for x in progress.get("chapters", [])
                    if x.get("number") == request["chapter"]), None)
    require(chapter is not None, "chapter not in progress")
    claim_path = book / ".workflow" / "claims" / (chapter["unit_id"] + ".json")
    require(claim_path.is_file(), "no durable claim")
    claim_bytes = claim_path.read_bytes()
    require(sha256(claim_bytes) == request["claim_sha256"], "claim revision changed")
    claim = strict_json(claim_path)
    require(claim.get("unit_id") == chapter["unit_id"] and
            claim.get("session_id") == request["session_id"] and
            claim.get("role") == role and
            claim.get("workflow_revision") == request["workflow_revision"],
            "claim owner/role/revision mismatch")
    expiry = claim.get("expires_at", "")
    try:
        when = datetime.fromisoformat(expiry.replace("Z", "+00:00"))
        require(when.tzinfo is not None and when > datetime.now(timezone.utc),
                "claim is expired")
    except (ValueError, TypeError) as exc:
        raise RequestError("invalid claim expiry") from exc
    source = book / chapter["source_path"]
    require(source.is_file() and sha256(source.read_bytes()) == request["source_sha256"],
            "source artifact SHA-256 mismatch")
    return chapter


_DRAFT_SEPARATOR = re.compile(rb"\r?\n(?:[ \t]*\r?\n)+")


def draft_source_block(source: bytes, offset: int) -> bytes | None:
    """Identify one entire blank-line-delimited block at a byte boundary."""
    start = 0
    for gap in _DRAFT_SEPARATOR.finditer(source):
        if start == offset:
            return source[start:gap.start()]
        if start > offset:
            return None
        start = gap.end()
    if start == offset:
        return source[start:].removesuffix(b"\n").removesuffix(b"\r")
    return None


def save_draft(book: Path, request: dict) -> dict:
    chapter = chapter_and_claim(book, request, role="translator")
    unit_id = chapter["unit_id"]
    require(re.fullmatch(r"chapter-[0-9]{6}", unit_id), "invalid draft unit")
    source = book / chapter["source_path"]
    extracted = book / "extracted"
    require(not extracted.is_symlink() and not source.is_symlink() and
            source.resolve().is_relative_to(extracted.resolve()), "unsafe draft source")
    offset = request["source_block_start"]
    block = draft_source_block(source.read_bytes(), offset)
    require(block is not None and block.strip() and
            sha256(block) == request["source_block_sha256"], "draft source block mismatch")

    path = book
    source_digest = request["source_sha256"]
    for component in (".workflow", "drafts", unit_id, source_digest):
        path /= component
        require(not path.is_symlink() and (not path.exists() or path.is_dir()),
                "unsafe draft directory")
        path.mkdir(exist_ok=True)
    path /= f"{offset}.json"
    require(not path.is_symlink() and (not path.exists() or path.is_file()),
            "unsafe draft target")

    receipt = {"unit_id": unit_id, "source_sha256": source_digest,
               "workflow_revision": request["workflow_revision"],
               "source_block_start": offset, "source_block_sha256": request["source_block_sha256"],
               "translation_sha256": request["translation_sha256"],
               "draft_path": path.relative_to(book).as_posix()}
    payload = {"schema_version": 1, **receipt, "translation": request["translation"]}
    try:
        with path.open("x", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        status = "saved"
    except FileExistsError:
        require(strict_json(path) == payload, "draft conflict")
        status = "already-saved"
    return {**receipt, "draft_status": status}


def execute(root: Path, engine: Path, request: dict) -> dict:
    global _ACTIVE_PINNED_RUNTIME
    _ACTIVE_PINNED_RUNTIME = None  # never inherit a previous request's pin
    book, _ = expected_book(root, request)
    if request["operation"] in {"pause-auto", "resume-auto"}:
        # Only change scheduling preference; never mutate chapter claims or evidence.
        mode = "chatops" if request["operation"] == "pause-auto" else "auto"
        control = book / ".workflow" / "auto-control.json"
        control.parent.mkdir(parents=True, exist_ok=True)
        control.write_text(json.dumps({
            "schema_version": 1, "mode": mode,
            "updated_by": request["session_id"],
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"auto_mode": mode}
    pinned_engine(root, engine, request["workflow_revision"])
    slug = request["book_slug"]
    chapter = str(request["chapter"])
    session = request["session_id"]
    op = request["operation"]
    # Full preflight precedes EVERY operation, including claims.
    cli(root, "book.py", "validate", slug)
    cli(root, "corpus.py", "verify", slug)
    if op == "claim":
        args = [slug, chapter, "--role", request["role"], "--session-id",
                session, "--json"]
        if "base_commit" in request:
            args += ["--base-commit", request["base_commit"]]
        if "shared_state" in request:
            pair = request["shared_state"]
            for filename, key in (("glossary.md", "glossary"),
                                  ("style-guide.md", "style_guide")):
                data = (book / filename).read_bytes()
                blob_sha = git(root, "hash-object", str(book / filename)).stdout.strip()
                require(blob_sha == pair[key], "frozen Git revision changed: " + filename)
                args += ["--" + ("glossary" if key == "glossary" else "style-guide") +
                         "-revision", sha256(data)]
        return cli(root, "book.py", "claim", *args)
    if op == "cleanup-claims":
        return cli(root, "book.py", "cleanup-claims", slug, "--json")
    if op == "defer-review":
        return cli(root, "book.py", "defer-review", slug, chapter,
                   "--reason", request["reason"], "--json")
    if op in {"renew-claim", "release"}:
        return cli(root, "book.py", op, slug, chapter, "--session-id", session, "--json")
    if op == "proposal-submit":
        unit = chapter_and_claim(book, request, role=request["role"])
        require(unit.get("status") in {"translated", "reviewed"},
                "proposal requires an accepted translation")
        translation = book / unit["translation_path"]
        require(translation.is_file() and not translation.is_symlink() and
                sha256(translation.read_bytes()) == request["translation_sha256"],
                "translation artifact changed")
        return proposal_cli(root, request)
    if op == "proposal-reconcile":
        return proposal_cli(root, request)
    if op == "draft-save":
        return save_draft(book, request)
    if op == "accept-translation":
        unit = chapter_and_claim(book, request, role="translator")
        path = book / unit["translation_path"]
        require(path.resolve().is_relative_to(book.resolve()) and
                not path.is_symlink(), "unsafe translation target")
        # Not durable until BOTH the canonical acceptance and receipt are pushed.
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(request["translation"].encode("utf-8"))
        return cli(root, "book.py", "accept-translation", slug, chapter,
                   "--session-id", session, "--json")
    if op == "review-record":
        unit = chapter_and_claim(book, request, role="reviewer")
        translation = book / unit["translation_path"]
        require(translation.is_file() and sha256(translation.read_bytes()) ==
                request["translation_sha256"], "translation artifact changed")
        with tempfile.TemporaryDirectory() as temp:
            evidence = Path(temp) / "quality-report.json"
            evidence.write_text(json.dumps(request["quality_report"], ensure_ascii=False),
                                encoding="utf-8")
            return cli(root, "book.py", "review-record", slug, chapter,
                       "--outcome", request["outcome"], "--session-id", session,
                       "--quality-report", str(evidence), "--json")
    if op == "accept-review":
        return cli(root, "book.py", "accept-review", slug, chapter, "--json")
    raise RequestError("unknown operation")


def reset(root: Path) -> None:
    git(root, "fetch", "--quiet", "origin", "main")
    git(root, "reset", "--hard", "origin/main")
    git(root, "clean", "-fd")


def process(root: Path, engine: Path, request_id: str) -> str:
    """Retries only a *rejected push*, never an ambiguous successful write."""
    for attempt in range(3):
        reset(root)
        request = None
        receipt_path = root / RESULTS / (request_id + ".json")
        if receipt_path.exists():
            return "already-recorded"
        request_path = root / REQUESTS / (request_id + ".json")
        if not request_path.is_file():
            return "request-disappeared"
        book_slug = None
        try:
            request = validate(strict_json(request_path), request_id)
            book_slug = request["book_slug"]
            outcome = execute(root, engine, request)
            # Literary mutations must pass canonical corpus preflight. An
            # operator's book-scoped Auto control changes no literary state
            # and must not depend on a temporary (un-pinned) engine checkout.
            if request["operation"] not in {"pause-auto", "resume-auto"}:
                cli(root, "book.py", "validate", book_slug)
                cli(root, "corpus.py", "verify", book_slug)
            status = "ok"
            error = None
        except (RequestError, OSError, subprocess.CalledProcessError, KeyError,
                TypeError, ValueError) as exc:
            status = "failed"
            outcome = None
            error = str(exc)[:1200]
            # No partial chapter mutation may accompany a failed request.
            git(root, "reset", "--hard", "HEAD")
            git(root, "clean", "-fd")
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt = {"schema_version": 1, "request_id": request_id,
                   "status": status, "operation": request.get("operation") if
                   request is not None else None, "result": outcome, "error": error}
        receipt_path.write_text(json.dumps(receipt, ensure_ascii=False,
                                           indent=2) + "\n", encoding="utf-8")
        paths = [str(RESULTS / (request_id + ".json"))]
        if status == "ok" and book_slug is not None:
            paths.append("books/" + book_slug)
        git(root, "add", "-A", "--", *paths)
        git(root, "-c", "user.name=book-translator-bot",
            "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit", "-m", "chat-ops: " + status + " " + request_id)
        pushed = git(root, "push", "origin", "HEAD:main", check=False)
        if pushed.returncode == 0:
            # Re-read the persisted receipt from the remote branch, not our
            # local worktree. The receipt and book mutation share one commit.
            git(root, "fetch", "--quiet", "origin", "main")
            remote = git(root, "show",
                         "origin/main:" + str(RESULTS / (request_id + ".json")),
                         check=False)
            if remote.returncode != 0 or remote.stdout != receipt_path.read_text("utf-8"):
                raise RuntimeError("published receipt could not be verified")
            reset(root)  # discard temporary pinned scripts and install marker
            return status
        # Git transports can fail after a successful push. Check the remote
        # receipt before considering replay; never blindly re-run an operation.
        refreshed = git(root, "fetch", "--quiet", "origin", "main", check=False)
        if refreshed.returncode != 0:
            raise RuntimeError("push failed and remote state cannot be verified")
        remote = git(root, "show",
                     "origin/main:" + str(RESULTS / (request_id + ".json")),
                     check=False)
        if remote.returncode == 0:
            if remote.stdout != receipt_path.read_text("utf-8"):
                raise RuntimeError("another writer published a conflicting receipt")
            reset(root)
            return status
        # Only a proven stale-head rejection is eligible for full revalidation.
        if not any(token in pushed.stderr.lower() for token in
                   ("non-fast-forward", "fetch first", "stale info")):
            raise RuntimeError("push was rejected for a reason other than concurrent head drift")
    raise RuntimeError("unable to publish request after 3 fresh-state attempts")


def request_group(path: Path) -> str:
    """Route malformed envelopes to an isolated failure-receipt lane."""
    try:
        data = strict_json(path)
        slug = data.get("book_slug")
        if isinstance(slug, str) and SLUG.fullmatch(slug):
            return slug
    except (RequestError, OSError):
        pass
    return "__invalid__"


def pending(root: Path, book_slug: str | None = None) -> list[str]:
    path = root / REQUESTS
    if not path.is_dir():
        return []
    return sorted(p.stem for p in path.glob("*.json") if HEX32.fullmatch(p.stem)
                  and not (root / RESULTS / p.name).exists()
                  and (book_slug is None or request_group(p) == book_slug))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--max-requests", type=int, default=100)
    parser.add_argument("--book-slug", help="Only process pending requests for this book")
    args = parser.parse_args()
    root = args.root.resolve()
    engine = args.engine.resolve()
    require(args.max_requests in range(1, 501), "invalid max requests")
    require(args.book_slug is None or args.book_slug == "__invalid__" or
            SLUG.fullmatch(args.book_slug) is not None, "invalid book scope")
    reset(root)
    ids = pending(root, args.book_slug)[:args.max_requests]
    print("Pending Chat requests:", len(ids))
    for request_id in ids:
        outcome = process(root, engine, request_id)
        print(request_id, outcome)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
