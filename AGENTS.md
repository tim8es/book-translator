# AGENTS.md

## Purpose

This file contains the small set of global invariants that apply to every Book Translator role. It is intentionally safe to auto-load.

Role-specific rules are selected through `agent-manifest.json.context_profiles`. Do not load every contract by default.

## Role routing

1. Read `agent-manifest.json` from the workflow revision selected for the current run or book.
2. Identify the current role: `bootstrap`, `orchestrator`, `translator`, or `reviewer`.
3. Load only the contract files named by that role's `context_profiles` entry from the same workflow revision.
4. When the book has an ACTIVE literary wave, append only the current role's
   `context_overlays.waves` contracts from the same manifest/revision. Do not
   apply the overlay outside waves or to another role.
5. For a source-edition update, append `context_overlays.source_update` only
   to the Orchestrator. Do not load it during ordinary translation.
6. Load another role's contract only when explicitly transitioning into that role
   or resolving a dependency documented by the active contract.

README is descriptive documentation, not execution policy.

## Durable state over chat history

When durable repository state is available, treat it as more authoritative than conversational memory.

Do not require prior chat history to resume work that can be reconstructed from the repository. Do not overwrite durable state with an assumption remembered from conversation when the files say otherwise.

## Workflow revision stability

Preserve an explicitly selected workflow revision for the active book run.

Do not silently move to a newer `main`, another branch, another tag, or another commit while operating on an existing book. Book-level workflow provenance controls resume behavior when it exists. An upgrade is an explicit transition governed by the setup/orchestration contracts.

If a concrete revision cannot be resolved, do not fabricate one and do not claim exact reproducibility.

## Source immutability

Treat source material as immutable input.

Never overwrite, rewrite, normalize in place, or replace the user's preserved original source as part of translation work. Derived extraction and translation artifacts must remain separate from the preserved source.

A later edition with a different source identity is a new source revision, not a replacement of the preserved original. Only the `orchestrator` may stage or promote that revision under its routed source-update contract.

For EPUB books, never infer extraction completeness from source-manifest hashes alone.
Before translation or review admission require a current, original-SHA-bound
`source-coverage.json` from independent EPUB text verification. Missing/stale
evidence or unsupported XHTML is blocking; do not manufacture or recreate
evidence from an already-extracted corpus without the exact original EPUB.
See `docs/SOURCE_COVERAGE.md`.

## Capability honesty

Use only capabilities that are actually available in the active environment.

Do not claim that files, commands, workers, Git operations, repository writes, reviews, validations, or deliverable artifacts were created or executed when they were not.

When a required operation is unavailable, state the exact limitation and use the documented fallback for the active role. Ask the user for a manual step only when no safe documented fallback exists.

## Shared-state ownership

Shared mutable book state is orchestrator-owned.

A `translator` or `reviewer` role may return artifacts, findings, warnings, and proposed glossary/style decisions, but must not independently race to persist shared state. State-transition details belong to `docs/ORCHESTRATION.md` and are loaded only by the `orchestrator` profile.

## User interaction

The workflow should require as little technical coordination from the user as possible.

Before asking a question, inspect the available conversation, attachments, source metadata, repository state, and manifest defaults. Ask only for a genuinely missing semantic input or a choice required to avoid destructive, ambiguous, or materially different work.

Do not ask the user to choose internal worker topology, directories, slugs, helper usage, or other safe technical defaults that the active contracts can determine.

## Privacy, copyright, and repository hygiene

- The canonical workflow repository is not a book-distribution repository.
- Use the user's designated book-state repository for authorized source files, extracted text, translations, review evidence, and output artifacts under the selected book workspace. A book-state repository may be public or private; public visibility alone is not a workflow blocker.
- When the destination and public visibility have been explicitly accepted by the user, do not require repeated confirmation for routine authorized book-state writes. Authorization to use a destination is not proof of publication rights for every source: respect applicable copyright, confidentiality, and material-specific restrictions.
- Never copy another user's or example book contents into a new workspace.
- Never commit credentials, API keys, tokens, or unrelated secrets.

## Shared workflow and book-repository boundary

- The canonical public `book-translator` repository owns shared translation, review, source handling, EPUB assembly, lifecycle logic, and their reusable tests. A book-state repository stores its own `books/<book-slug>/` state and may carry minimal repository-specific Actions entrypoints or private integration adapters; it must not become a second fork of the shared engine.
- A book name, slug, or one-off delivery must **not** result in a dedicated `.github/workflows/*<book>*` workflow or a copied book-specific implementation. Use an existing parameterized workflow, or design one reusable workflow for all books. The caller supplies the book/job identity and executes the exact immutable `metadata.json.workflow.resolved_revision` selected for that book.
- When an urgent one-off repair exposes a missing shared capability, improve the canonical public implementation and its regression tests rather than shipping a permanent per-book Action. Preserve existing pinned book revisions unless an explicit workflow upgrade is authorized.
- Historical per-book Actions are deployment debt: do not reproduce them and do not delete them without first verifying replacement behavior, downstream dependencies, and existing book artifacts. Keeping an old Action temporarily does not make it normative.
- Runtime secrets belong in the book repository's protected Actions secret/variable configuration, not in the public engine, committed JSON state, source files, or logs.

## Scope discipline

Keep Book Translator file-based, inspectable, and resumable.

Do not introduce a database, backend, queue, web UI, mandatory LLM SDK, mandatory API key, or external orchestration service unless a later task explicitly requires it.

Preserve clear role boundaries instead of compensating for ambiguity by loading more context.
