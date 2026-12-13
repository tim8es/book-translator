# Agent setup protocol

This file is authoritative for workflow revision resolution, capability detection, installation layout, collision handling, workspace persistence selection, and installation provenance.

It is loaded by the `bootstrap` context profile together with `AGENTS.md`. It does not define literary translation, review criteria, chapter sequencing, or durable chapter-state transitions.

After setup, transition to the `orchestrator` context profile from `agent-manifest.json`. Setup policy is no longer part of Translator or Reviewer context.

## Resolve the workflow revision

Start from the repository/ref supplied by the user:

- preserve an explicitly pinned branch, tag, commit, or branch URL;
- otherwise use `version_policy.default_ref` from `agent-manifest.json`.

When possible, resolve the requested ref once to a concrete commit SHA before doing writable work.

Use one coherent workflow revision for all contract and runtime files selected during setup. Do not silently move to another ref or a newer `main` during the active run. If a concrete revision cannot be resolved, keep the most specific requested ref available, record `null` for the unresolved SHA, and do not claim exact reproducibility.

## Detect capabilities

Determine from the active environment whether you can:

- access the selected repository ref/revision;
- write files;
- use Git;
- run Python;
- read the supplied source format;
- create isolated workers or subagents;
- create or access a persistent workspace/repository;
- create the requested final artifact format.

Do not ask the user to enumerate capabilities the environment can reveal directly.

Capability detection is setup information. Execution topology is chosen later under `docs/ORCHESTRATION.md`.

## Choose workspace persistence

Choose the workspace model from the user's requested scope and the capabilities actually available in the environment.

### Transient web workspace

A temporary writable web/cloud workspace is acceptable when the requested work can reasonably finish within that environment and durable cross-session persistence is not required.

Do not use a fixed chapter-count threshold to make this decision. Chapter and book sizes vary too much for a number such as ten chapters to be meaningful.

Do not claim that a web interface provides a permanent virtual machine, permanent filesystem, GitHub repository creation, or cross-session persistence unless the active environment actually exposes that capability.

If the environment is transient, record/export as much valid state as the environment permits and be explicit that later resume cannot be guaranteed from that workspace alone.

### Persistent writable workspace

For a full-book, long-running, or multi-session translation, prefer a **persistent writable workspace** when one is available. This may be:

- a user-designated GitHub/repository workspace accessible to the agent (public or private, subject to the global repository rules);
- a local filesystem workspace;
- another durable repository/filesystem provided by the active environment.

A persistent workspace is the preferred durability boundary because repository/book state can be reconstructed without depending on prior chat history.

Do not claim that a private repository, remote, push, or cloud workspace was created unless the active environment actually performed that operation.

### Multiple books in one installation

One Book Translator installation may contain **multiple books** under separate `books/<book-slug>/` workspaces.

The book directory is the default durable storage boundary for one book. Each book keeps its own source, extraction, translation, metadata/provenance, progress, glossary, style guide, source-integrity state, source-edition revision history, and output.

Do **not** require a permanent branch per book as the default storage model. Permanent per-book branches make book discovery, shared workflow updates, and beginner operation harder.

Git branches or worktrees are **optional** isolation tools for advanced/concurrent execution when the active environment can manage them safely. They are not required for normal multi-book storage and should not be pushed onto a nontechnical user as a prerequisite.

If a book needs stronger privacy or organizational isolation, a separate private repository/workspace is a valid alternative.

## Obtain a writable installation

### Standalone filesystem + Git

For a standalone checkout, resolve the requested ref and then check out that exact revision:

```bash
git clone https://github.com/tim8es/book-translator.git
cd book-translator
git checkout --detach <resolved-revision>
```

Do not use a default-branch-only shallow clone strategy when it would prevent an explicitly requested branch, tag, or commit from being resolved and checked out.

For a standalone Book Translator repository, `install_root` is `.`.

### Repository API without shell

Read every required runtime file from the same resolved revision and create the equivalent runtime installation in the writable target workspace.

Never mix files fetched from different workflow refs or revisions.

### Existing repository collision policy

When Book Translator is integrated into an existing repository, inspect all runtime target paths before writing.

**Never overwrite a pre-existing unrelated file.** Use this deterministic policy:

1. If all runtime target paths are absent, or already contain the same Book Translator-managed files, use `install_root = "."`.
2. If any runtime path conflicts with an unrelated host file, do not replace, merge, or rewrite that file automatically.
3. Install the **entire** Book Translator runtime set under `install_root = ".book-translator"`.
4. Never split one Book Translator installation between the host root and `.book-translator/`.
5. If `.book-translator/` itself contains unrelated conflicting content and ownership cannot safely be established, stop before writing and ask only for the minimum choice required to avoid overwriting user data.

For a namespaced installation, examples include:

```text
.book-translator/AGENTS.md
.book-translator/docs/ORCHESTRATION.md
.book-translator/docs/TRANSLATION.md
.book-translator/docs/TRANSLATOR.md
.book-translator/docs/REVIEWER.md
.book-translator/scripts/book.py
.book-translator/scripts/corpus.py
.book-translator/scripts/workflow/
.book-translator/books/<book-slug>/
```

Helper commands are run relative to the chosen installation root, for example:

```bash
python .book-translator/scripts/book.py validate <book-slug>
python .book-translator/scripts/corpus.py verify <book-slug>
```

when `install_root` is `.book-translator`.

## Runtime installation set

Relative to `install_root`, a normal runtime installation contains:

- `SKILL.md`;
- `AGENTS.md`;
- `agent-manifest.json`;
- `docs/AGENT_SETUP.md`;
- `docs/ORCHESTRATION.md`;
- `docs/TRANSLATION.md`;
- `docs/TRANSLATOR.md`;
- `docs/REVIEWER.md`;
- `docs/templates/`;
- `scripts/book.py`;
- `scripts/corpus.py`;
- `scripts/workflow/`;
- `books/.gitkeep` for an empty book root.

A development copy additionally contains repository-development files such as:

- `tests/`;
- `.github/`;
- `.gitignore`;
- `LICENSE`;
- `README.md`;
- `docs/COMMIT_DISCIPLINE.md`.

`docs/COMMIT_DISCIPLINE.md` defines contributor Git boundaries, revert/recovery expectations, and release-integration history guidance. It is development/audit guidance, not part of the bounded runtime context for Translator or Reviewer roles.

Do not copy a real book workspace from the canonical repository into a new installation.

## Record installation provenance

After `install_root` and the workflow revision are known, write `<install_root>/.book-translator-install.json`:

```json
{
  "schema_version": 1,
  "canonical_repository": "https://github.com/tim8es/book-translator",
  "requested_ref": "main",
  "resolved_revision": "<concrete-commit-sha>",
  "install_root": "."
}
```

Use the actual requested ref and actual installation root. If a concrete revision cannot be resolved, use `null` for `resolved_revision`; never fabricate a SHA.

The installation record describes the workflow currently installed at that root. It does not override provenance already recorded for an existing book.

## Required semantic inputs

The required semantic inputs are declared by `agent-manifest.json.required_user_inputs`.

Before asking the user for a missing input, inspect the conversation, attachments, workspace, filename, and source metadata. Do not ask for technical defaults that can be derived safely.

If the required inputs are already available, setup should continue without an extra confirmation step.

## Helper and source-format capability

`scripts/book.py` and `scripts/corpus.py` are optional command-line helpers and use only the Python standard library. When Python is available, `book.py` handles structural extraction/validation/build operations plus later-source revision staging/promotion, and `corpus.py` handles source-corpus sealing, SHA-256 verification, and batch recovery of the active edition.

The source formats `book.py` can extract automatically are declared in `agent-manifest.json.source_formats.automatic_helper`. Formats declared in `agent_dependent` require reliable format handling by the active agent or an explicit minimal conversion/extraction step.

For EPUB extraction, preserve the package/spine reading order; do not assume every XHTML resource is a chapter.

For HTML, XHTML, Markdown, and text sources, follow explicit document structure. If chapter boundaries are ambiguous, preserve a larger unit rather than inventing chapters.

For DOCX or PDF, do not claim automatic helper support that does not exist. Continue only when the active environment can read/extract the source reliably or the minimum required conversion has been provided.

## Read-only fallback

If no writable installation is possible, identify the exact unavailable operation and the smallest manual step required.

Do not claim setup, file writes, Git operations, commands, workers, repositories, persistence, or artifacts were created when they were not.

## Setup handoff

Setup is complete when:

- one coherent workflow ref/revision has been selected;
- the `bootstrap` contracts and installed runtime files come from that same revision;
- an appropriate transient or persistent workspace model has been selected from actual capabilities and requested durability;
- a writable `install_root` was selected without overwriting unrelated host files, or the exact read-only limitation was stated;
- installation provenance was recorded as specifically as the environment permits;
- relevant capabilities, including Python/source-format support, workspace persistence, and isolated workers, were detected;
- manifest-required semantic inputs are available or are the only identified missing inputs.

Then transition to the `orchestrator` context profile. Do not carry this setup document into Translator or Reviewer context merely because it was read during bootstrap.

## GitHub API storage capabilities

GitHub API storage is available when the environment can address a concrete repository, branch, and optional book root prefix. The root prefix scopes logical Workflow paths such as `progress.json` to the selected book without leaking repository-relative mechanics into domain code.

Read capability requires GitHub Contents metadata plus tree and blob reads. Mutable coordination additionally requires Contents write capability on the selected branch. A permission failure is a capability failure; do not substitute a different repository or branch silently.

### Binary source handoff across isolated Chat environments

Some Chat clients expose an attached EPUB to a local Python/filesystem container while authenticated GitHub operations run through a separate connector. If the local container cannot resolve or reach `github.com`, `git clone`/`git push` will fail even though GitHub API reads/writes work. This is a transport-boundary limitation, not proof that the source cannot be admitted.

Before asking the user to upload the source manually, test available authorized file handoff options:

1. Verify the exact local attachment's byte length and SHA-256; inspect destination-repository visibility and apply the global repository rules in `AGENTS.md`. Public visibility alone does not prevent authorized writes to the user's designated book-state repository. Reuse the user's explicit acceptance of that destination and visibility for routine authorized writes rather than asking again for each upload.
2. Prefer ordinary Git when functional. Otherwise, if a user-controlled file provider is connected and permits local-file upload plus authenticated raw read, use it as a **temporary binary relay**, not as canonical book state. For example: upload the attachment to a temporary, non-shared Google Drive file, then read its base64 payload **inside the same connector-orchestration call** that invokes GitHub `create_blob(encoding="base64")`. Do not expose base64 to chat, model output, logs, or repository text shards.
3. Check returned Git blob SHA against `git hash-object <original-file>` (Git blob SHA-1, distinct from the source SHA-256). Add that blob at the intended source path by creating a tree and commit based on a freshly read repository HEAD. Move the branch with a non-forcing expected-HEAD compare-and-swap. Re-read GitHub Contents metadata to confirm exact blob SHA and byte count. Never overwrite an existing source without the applicable source-edition protocol.
4. Execute or observe the pinned workflow's official extraction and source-coverage checks. Verify the resulting `metadata.json`, `progress.json`, `source-coverage.json` and source revision; an uploaded source or successful transport alone is **not** translation admission.
5. After the original is durably verified at the intended destination, delete the temporary relay copy where authorized. Leave the user's existing source or Library copy untouched.

The relay is optional; do not make Google Drive or any third-party provider a mandatory workflow dependency. If no authorized binary transfer path exists, report the **specific missing bridge** and preserve local draft work rather than asserting that all GitHub operations are unavailable. Never fabricate a successful GitHub write or skip the original-bound EPUB completeness gate.

Credentials are runtime transport secrets and are never persisted in book metadata, progress, claims, review ledgers, generated reports, or installation provenance. Do not log or echo authorization tokens in failure text.

GitHub Actions are not required for GitHub API storage execution. They may remain a development CI harness, but runtime orchestration must work directly through the GitHub API backend.
