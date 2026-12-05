# Orchestration protocol

This file is authoritative for Book Translator execution topology, durable state transitions, claims, review evidence, source integrity, resume behavior, finalization, and output sequencing. The repository supports one current workflow contract; older workspace formats must be converted outside the production runtime before use.

The Orchestrator loads the selected revision's `agent-manifest.json`, follows its `context_profiles` and action-specific `context_overlays`, and uses `metadata.json.workflow` as durable provenance. Load `source_update` instructions only when updating an edition, and `waves` instructions only when managing an active literary wave. `contract_read_order` is not a supported routing mechanism. Do not silently reinterpret an incompatible workspace as current state.

The literary fidelity standard lives in `docs/TRANSLATION.md`; role-specific instructions live in `docs/TRANSLATOR.md` and `docs/REVIEWER.md`. Commit boundaries and recovery-friendly history are defined in `docs/COMMIT_DISCIPLINE.md`.

## Execution topology

Preferred execution uses isolated workers:

```text
Orchestrator
  -> translator role
  -> durable translation acceptance
  -> reviewer role
  -> durable review evidence
  -> orchestrator promotion
  -> next chapter
```

When isolated workers are unavailable, use `single_agent_bounded_context`: construct the Translator context, finish that role, then reconstruct an independent Reviewer context from durable files. Do not pass hidden Translator reasoning to the Reviewer and do not collapse translation and review into one pass.

Only the orchestrator may update global mutable state such as `progress.json`, `glossary.md`, `style-guide.md`, source integrity state, workflow provenance, and other book-wide decisions. Workers may return artifacts and proposals; shared-state proposals are reconciled through the central compare-and-swap path.

Glossary semantics belong to the literary workers. The orchestrator validates the model-authored proposals, checks source/target support, avoids duplicates and conflicting renderings, and reconciles additions through the existing audited proposal path. Technical EPUB structure is not sufficient to generate lexical decisions. Keep existing glossary bytes unchanged unless a current accepted proposal justifies a new or enriched entry; a change of an established rendering or classification requires explicit reconciliation. Empty notes are valid. No separate model invocation is needed.

### ChatOps literary memory

The ChatOps transport supports the existing pinned `ProposalManager` without a model API or direct edits to shared files. A chat orchestrator must read the current glossary/style guide and accepted artifact, and collect recurring source-supported literary decisions as part of each translation/review work cycle. Empty notes are valid only if no new decision is warranted. Do not postpone all decisions until book completion.

1. For a worker that may propose a change, use the `claim` request with `base_commit` (current state Git HEAD) and `shared_state: {"glossary": "<Git blob SHA>", "style_guide": "<Git blob SHA>"}`; verify its successful receipt. Read the frozen shared files. Do not fabricate snapshot values. Existing snapshot-less claims remain valid for their original operations but cannot submit proposals.
2. Once the chapter translation is accepted, and while the worker owns the live claim, send `proposal-submit` with the common request envelope and exactly these extra fields: `role` (translator/reviewer), `target` (glossary/style_guide), `suggestion` (complete proposed UTF-8 file content, preserving unrelated decisions), `rationale` (source/target evidence and reasoning), `source_sha256`, `translation_sha256`, `claim_sha256`. Inspect the durable receipt and immutable proposal. This step cannot edit the shared file.
3. Finish the worker's chapter operation and release its claim before reconciling shared state; do not invalidate a frozen snapshot needed for translation acceptance or independent review. As orchestrator, re-read the proposal, exact current source/target and both shared files. Check evidence, existing decisions, duplicate/conflicting entries and scope; send `proposal-reconcile` with the common envelope, the proposal ID, `decision: "accept"` or `"reject"` and a nonempty `reason` only for rejection. Use the receipt's resolution status (accepted/rejected/stale), not just the outer transport status. The accepted replacement is the immutable suggestion; changing the suggestion requires a new proposal.
4. Every reconciliation may change either shared revision. A second proposal against the old snapshot is stale, even if it targets the other file. Re-read the current files, obtain a new eligible worker claim with a current frozen snapshot, and make a fresh source-supported proposal for the remaining change. A reviewer claim may be used to collect such decisions from an accepted, unreviewed chapter; releasing it without review does not imply PASS. Never fabricate a worker claim, review result, proposal resolution or rewrite the book workflow revision.
5. Before moving on, check accepted resolution and resulting shared file hash in durable state. Use the updated shared context for the next worker. ChatOps remains autonomous: no API key, external literary model, separate user approval, or arbitrary command execution is needed. If a pinned engine lacks the proposal manager, fail closed and report the exact compatibility gap rather than silently upgrading or bypassing the pinned contract.


## Supported workspace

A supported book lives at `books/<book-slug>/` and has current-schema durable state:

```text
books/<book-slug>/
├── source/
├── extracted/
├── translated/
├── output/
├── source-revisions/
├── metadata.json
├── progress.json
├── review-ledger.json
├── source-manifest.json
├── source-coverage.json (required for verified EPUB)
├── source-revisions.json
├── glossary.md
└── style-guide.md
```

The current workflow requires explicit workflow provenance, source identity, a sealed source manifest, and machine review evidence. Missing schema versions, lifecycle-only review state, and unsealed historical workspace shapes are unsupported rather than alternate execution modes.

For a new book, prefer:

```bash
python scripts/book.py extract <source-file> --slug <book-slug> --target-language <language>
python scripts/corpus.py seal <book-slug>
```

Initialization preserves the supplied source, real reading order, stable unit identities, `metadata.json.workflow`, an empty review ledger, glossary/style state, sealed source identity, and the immutable initial source revision `source-000001`.

## Corpus preflight

Run a book-wide corpus preflight before dispatching literary work and again whenever source/repository state may have changed:

```bash
python scripts/book.py validate <book-slug>
python scripts/corpus.py verify <book-slug>
```

The preflight verifies chapter counts and paths, preserved source identity, every extracted artifact, and the SHA-256 values in `source-manifest.json`. A mismatch is blocking; never regenerate a manifest merely to bless changed bytes.

For EPUB, SHA seals alone do not prove extraction completeness. The current
workflow additionally requires an independent `source-coverage.json` attestation
bound to the original EPUB and every extracted chapter. Missing or stale
coverage blocks translation, review dispatch, and build. Before migrating an
older EPUB workspace, use `book.py source-coverage <slug> --source <exact-epub>`
without writing, then `--record` only on success; see
[coverage contract](SOURCE_COVERAGE.md). Never treat an unrun command as proof.

If the exact trusted source is available but the extracted tree is damaged, restore the complete source corpus in one batch:

```bash
python scripts/corpus.py restore <book-slug> <source-file>
```

Do not repair missing extracted chapters one at a time. Do not substitute a later edition or same-named source whose identity differs. After restore, run structural validation and `python scripts/corpus.py verify <book-slug>` before dispatching literary work.

### Optional PDF layout trial for newly initialized ChatOps books

Use this trial only when the new book comes from a PDF and the requested
EPUB should retain its original layout elements. It is not a new default
extractor, a requirement for text-only output, or a migration for existing
books. Do not use it to change Auto, Telegram intake, or source-EPUB
preservation. Keep the original PDF unchanged.

1. Before dispatching literary work, compare the original PDF (including
   rendered pages) with the derived corpus. Record the original file SHA-256,
   canonical source revision, PDF page ranges and expected reading-order
   units. Inventory cover and title, readable credits, contents labels and
   destinations, and scene-break positions in the per-book handoff. Distinguish
   absent-in-source, preserved, and not yet verified. Check the navigation
   targets, not just the visible labels. Compare a representative body page
   for column order, paragraph breaks, omissions, running headers and footers.
   For a scan or ambiguous extraction, explicitly record what remains uncertain;
   OCR or a sample comparison is not proof of whole-book text coverage.
2. Keep meaningful material such as credits and contents labels in canonical
   source units so it follows normal translation and independent review.
   Store only verified artwork and its placements as derived layout inputs,
   never as replacement text. Before work starts, correct and reseal incomplete
   input through the existing source-handling flow. If accepted work already
   exists, use the pinned source-revision flow; never edit sealed extraction
   files or quietly reuse stale hashes.
3. In an isolated sample copy, assemble a preview containing the cover, title,
   a linked contents entry and a representative body scene break using an
   explicitly selected compatible EPUB builder. Inspect rendered pages, open
   the test link and run EPUBCheck. Record the builder revision, result and
   unresolved gaps in the existing book handoff. Explicitly label unreviewed
   output as preview; do not weaken the final independent-review gate.
4. If an element cannot be verified, report the specific gap and keep any
   claim of layout fidelity pending. This trial does not turn a preview into
   a final deliverable or change the existing corpus validation. A plain
   EPUB may remain an option if the owner accepts that narrower output.

## Source edition changes

A later edition is not corpus repair. If a supplied source has a different trusted identity, follow `docs/SOURCE_UPDATES.md` instead of overwriting the active source or using `corpus.py restore`.

The Orchestrator stages the complete candidate corpus and lets the workflow classify exact reuse, changed units, new units, and deletions:

```bash
python scripts/book.py update-source <book-slug> <later-source> --json
```

Reading-order `number` is not durable identity. Claims, translation acceptance, review evidence, and output provenance bind to stable `unit_id` values and exact artifact hashes. Therefore an inserted unit may renumber later units without forcing unnecessary retranslation or re-review of hash-identical work.

Deletions are destructive edition changes and remain staged until explicitly approved. A pending source-promotion recovery marker blocks literary work and output until the same promotion is recovered or completed.

## Source-edition updates

When a user supplies a later edition of an existing book, do not run initial extraction again and do not overwrite the active source. Load the Orchestrator's `docs/SOURCE_UPDATES.md` contract and use the source revision lifecycle.

The normal command is:

```bash
python scripts/book.py update-source <book-slug> <new-source> --json
```

The update path compares the complete candidate corpus with the active sealed corpus, preserves stable `unit_id` values for proven matches, reuses exact unchanged translation/review state, invalidates changed/new units, and creates an immutable source revision snapshot before promotion.

A deletion is a destructive edition change and stays staged until explicitly allowed. A persistent `.workflow/source-promotion.json` marker is a recovery barrier: while it exists, do not dispatch literary work, finalize, or build output. Recover the recorded promotion first.

Source unit `number` is current reading order only. Claims and evidence bind to stable `unit_id`; never derive identity from a shifted chapter number after a source update.

Frontmatter, summaries, author notes, afterwords, and other auxiliary reading-order units follow the same source revision, translation, review, and output rules.

## Lifecycle

The current lifecycle is:

```text
pending -> extracted -> translated -> reviewed
```

- `pending`: usable source unit is not ready.
- `extracted`: source unit exists and may be translated.
- `translated`: canonical translation has passed machine translation acceptance but lacks accepted current review.
- `reviewed`: the exact canonical translation has current PASS evidence and has been promoted by the Orchestrator.

Do not translate multiple chapters concurrently by default. Sequential execution preserves terminology, voice, ambiguity, and continuity decisions:

```text
T1 -> R1 -> durable state -> T2 -> R2 -> durable state
```

Explicit parallel execution is invocation-scoped only through `resume --parallel N` with `N > 1`.

## First-chapter pilot before manual ChatOps fan-out

For a newly initialized book in manually coordinated ChatOps, complete a
small editorial pilot after corpus preflight and before the first parallel
translation dispatch. This applies to new runs governed by this contract,
not to existing pinned books, resumed books with literary work already
underway, source-edition updates, Auto, or Telegram intake. Do not create a
second queue, change the pin, or add a new lifecycle state.

1. Choose the first two substantive reading-order units. If the whole scope
   has only one substantive unit, use that one. A cover or navigation-only
   unit is not a terminology sample; all such units still follow their normal
   review and build requirements. Keep the pilot in reading order.
2. Use the normal sequential path for each pilot unit: Translator claim,
   translation acceptance, claim release, independent Reviewer claim,
   review, and downstream acceptance through the ordinary lifecycle.
   Compare recurring supported names, terms and voice across the sample;
   do not invent empty decisions or reopen reviewed units implicitly.
3. Reconcile supported glossary/style proposals through the existing ChatOps
   proposal path after releasing the corresponding claim. Persist accepted
   decisions in the book state repository. If no decision is warranted, note
   that outcome in the existing handoff; do not manufacture a glossary entry.
   If a changed rendering affects a reviewed pilot unit, use the existing
   correction/reopening path and require independent review of the change.
4. After the pilot units have current independent PASS evidence and relevant
   proposals are resolved, re-read repository HEAD and the current glossary
   and style snapshots. Use those values for the first eligible parallel
   dispatch. Parallelism must still be explicitly authorized; the pilot cannot
   grant it. If a claim is stale or review is blocked, use the existing recovery
   path instead of bypassing a guard.

Example: for a new book with a cover and three short story chapters, pilot
chapters 1 and 2. An independently reviewed recurring term can be reconciled
after the relevant claim is released; chapter 3 then uses the updated snapshot.
The cover still follows the existing pipeline. For a resumed book with ongoing
chapter work, continue from durable state without inserting the pilot.

## Manually opened parallel chat sessions

The user creates chat sessions explicitly. The workflow **never assumes it can
create agents or start other conversations**. A session may process a bounded
sequence of chapters while independently acquiring and releasing a claim for
each unit. The plan is not a durable lock.

Generate balanced, read-only session workpacks:

```bash
python scripts/book.py plan-sessions <book-slug> --sessions 3 --json
```

The command partitions available translation/review work by extracted-source
byte size into contiguous groups; it skips reviewed and currently claimed units.
Every new planning invocation creates a fresh cryptographic dispatch ID so
independently opened chats cannot accidentally share a claim owner identity.
To reconstruct the **same saved dispatch** only, pass its exact
`--dispatch-id <32-hex-id>`; never reuse that ID for a new dispatch.
The response contains stable unit IDs, current operations, a session identifier,
the pinned workflow revision, Git HEAD, glossary/style revisions, and instructions
to paste into separate conversations. Each chat must re-read authoritative
state before acting; proposals cannot authorize writes.

If local Git is unavailable, obtain the repository HEAD SHA using GitHub and
pass `--base-commit <sha>` to the planner or `resume --parallel`. A GitHub-only
chat may assemble equivalent workpacks from the same repository state without
pretending it executed a local command.

Persisted dispatches and read-only restart recovery are documented in
[Session Runtime and Benchmark](SESSION_RUNTIME.md). Use plan-sessions --save
to preserve workpacks and session-next to re-evaluate live state. Neither
command authorizes a chapter mutation or substitutes accepted checkpoints.

A workpack is advisory: use the claim/acceptance protocol below to coordinate
real concurrent writes. If a snapshot changes, re-plan or refresh affected
chapters. Do not reserve an entire range for the duration of a lengthy session.

## Durable claims

A worker may not start literary work without owning a durable claim for the exact unit and role:

```bash
python scripts/book.py claim <book-slug> <chapter-or-range> \
  --role <translator|reviewer> \
  --session-id <session-id>
```

Inspect ownership with:

```bash
python scripts/book.py claims <book-slug>
```

Long-running sessions should renew a live claim before the lease expires:

```bash
python scripts/book.py renew-claim <book-slug> <chapter> \
  --session-id <session-id> --lease-seconds 3600
```

Renewal preserves the original claim identity, recorded workflow revision, and
frozen glossary/style snapshot. It cannot resurrect an expired claim or take
another session's claim. After an interruption, inspect claims and the existing
translation draft; an expired claim requires explicit cleanup followed by fresh
admission and revalidation before acceptance.

Expired claims remain occupied until auditable cleanup:

```bash
python scripts/book.py cleanup-claims <book-slug>
```

Release only from the owning session after its result is accepted or explicitly abandoned:

```bash
python scripts/book.py release <book-slug> <chapter-or-range> --session-id <session-id>
```

### Parallel snapshot binding

For explicit parallel work, obtain the planning snapshot from `resume --parallel N` and pass the exact returned values into claim acquisition:

```bash
python scripts/book.py claim <book-slug> <chapter> \
  --role <translator|reviewer> \
  --session-id <session-id> \
  --base-commit <context.base_commit> \
  --glossary-revision <context.shared_state_revisions.glossary> \
  --style-guide-revision <context.shared_state_revisions.style_guide>
```

Human output exposes the same `--base-commit`, `--glossary-revision`, and `--style-guide-revision` values. If the frozen shared-state snapshot drifts, reject stale work rather than overwriting newer state.

## Translator boundary

Translator context contains only the current Translator `context_profiles` contracts plus bounded durable inputs: metadata, glossary, style guide, source unit, necessary continuity context, and target artifact path.

A written translation file is not a durable state transition. While the matching Translator claim is live, accept the canonical artifact with:

```bash
python scripts/book.py accept-translation <book-slug> <chapter> \
  --session-id <translator-session>
```

`accept-translation` verifies the current workflow revision, owning live Translator claim, canonical source/translation bytes, artifact SHA-256 identity, and any frozen shared-state snapshot. A successful acceptance persists exact `translation_acceptance` evidence in `progress.json`; only its successful compare-and-swap may advance `extracted -> translated`. Release the Translator claim afterward.

## Reviewer boundary

Reviewer context contains the exact source, canonical translation, current glossary/style decisions, bounded continuity context, and the shared `docs/TRANSLATION.md` and role-specific `docs/REVIEWER.md` contracts. It does not receive hidden Translator reasoning.

The Reviewer outcome is `PASS` or `CORRECTIONS_REQUIRED`. Chat output alone is not authoritative review coverage. Record the outcome while the Reviewer claim is live:

```bash
python scripts/book.py review-record <book-slug> <chapter> \
  --outcome PASS|CORRECTIONS_REQUIRED \
  --session-id <reviewer-session>
```

Inspect machine review state with:

```bash
python scripts/book.py reviews <book-slug>
```

A current PASS is bound to the exact source hash, translation hash, workflow revision, and review contract revision. Changing the artifact makes prior evidence stale. Markdown review notes may be useful context, but they are not authoritative review coverage.

`CORRECTIONS_REQUIRED` keeps the unit translated. Apply corrections through the Translator boundary and run an independent review again. A current PASS is necessary but does not itself mutate lifecycle state. Promote only through:

```bash
python scripts/book.py accept-review <book-slug> <chapter>
```

`accept-review` re-resolves current PASS evidence and compare-and-swaps `progress.json`; missing, stale, mismatched, or `CORRECTIONS_REQUIRED` evidence cannot produce `reviewed`.

## Structured correction protocol (all runtimes)

The public `scripts/workflow/correction_protocol.py` module defines a
backend-neutral, **pure** contract for bounded reviewer-linked edits. It is
also available as an explicitly pinned compatibility helper for an older
book's private automation adapter; loading a helper does not silently upgrade
the book's literary workflow revision.

The Orchestrator derives the permitted operation and fields from the current
SHA-bound `quality_report.findings[].translation_anchor`, **not** the
reported error category. A non-null translation anchor permits strictly
reviewer-bound edits; only a null anchor may request a model-selected
`insertion_anchor`. The model may propose words, but cannot redefine a
reviewer's exact target coordinates. Source omission repairs must be
nonempty and bounded to the missing passage. Reject an oversized insertion,
a whole-unit rewrite disguised as a local patch, an incorrect/ambiguous
insertion address, and altered EPUB/link delimiters without modifying the
accepted artifact.

Provider errors have different handling from model-output protocol errors.
For a classifiable protocol failure, an Auto or ChatOps adapter may reserve
one additional tracked call with explicit error feedback and typed field
requirements. Never replay an unsafe output, treat a protocol retry as
proof of literary correctness, silently increase a maximum size, or count
a transport failure as a schema error.

After bounded unsuccessful corrections, use the canonical `defer-review`
with the latest unchanged rejected artifact and explicit evidence. Continue
other eligible units without declaring the book complete. If every remaining
unit needs attention, return a visible `needs_attention` result and require
actual correction plus independent PASS before final EPUB.

## Source-bound deferred translation / needs attention

When an extracted unit has exhausted **bounded model-output repair** (invalid
JSON, unsafe model-produced markup, or incomplete candidate translation),
the Orchestrator may use the canonical command:

```bash
python scripts/book.py defer-translation <slug> <chapter> --reason model-output-exhausted
```

A probable truncation after bounded repairs uses `model-coverage-exhausted`.
Only a validated, independently extracted **untranslated** unit with a current
source SHA-256, no active claim, a valid sealed corpus and preflight may be
deferred. Do not defer transport errors, provider configuration, rate limits,
source corruption, unsafe/unknown source identity or Git/CAS problems. Those
failures are infrastructure/recovery concerns and **cannot** be deemed safe
model-output failures.

The same `.workflow/needs-attention.json` queue accepts either the existing
legacy review entry or an explicit `kind: translation` entry with exact
`unit_id`, `source_sha256`, `reason` and timestamp. No review record,
translation acceptance, or PASS is synthesized. Existing review queue entries
remain readable without migration. The shared canonical `resume` planner
skips exactly current source-bound entries (both serial and parallel plans)
while selecting other independent units. A source change or accepted
translation automatically makes that entry inactive. Every outstanding entry
keeps `resume` at `needs_attention` rather than `complete`. Final EPUB
must not be built until every unit has current independent PASS.

To retry one unchanged attention item after diagnosis, use the explicit,
CAS-checked command:

```bash
python scripts/book.py retry-attention <slug> <chapter>
```

It refuses stale or changed evidence and active claims. External model
fallbacks and retry budgets belong to the Auto adapter; the canonical queue
never authorizes an automatic retry of unknown/corrupted input or unlimited
API calls. Existing books keep their pinned workflow revision and acquire
these new canonical commands only through an explicit revision migration.

## Deferred review / needs attention (all runtimes)

A single unit that exhausts bounded correction or review attempts must not stall
unrelated chapters. The Orchestrator records a reviewed, rejected exact artifact
using `python scripts/book.py defer-review <slug> <chapter> --reason correction-limit`
(or `model-anchor-retries`, `review-round-limit`, `operator-attention`).
The canonical repository stores `.workflow/needs-attention.json`, a
compare-and-swap, workflow-revision- and source/translation/review-hash-bound
queue. This is **not** a lifecycle state or a reviewer PASS: the affected unit
remains `translated` with its `CORRECTIONS_REQUIRED` review, and all
unresolved findings remain intact.

Both ChatOps and Auto use the canonical `book.py resume` resolver: it skips
only current queue entries with exactly matching artifact and reviewer evidence.
A changed translation, a fresh review, or an accepted PASS invalidates the old
skip automatically. The queue cannot waive a preflight error, an active claim,
or a missing extracted source. If every other unit is handled, `resume`
returns `needs_attention` with the remaining IDs instead of `complete`.
Only after all units have current PASS and have been promoted to `reviewed`
can normal `finalize` and EPUB build run. The operator explicitly resolves
the deferred units by valid new work and review; do not manufacture PASS,
silently promote unreviewed text, or hide attention entries.

The correction-attempt budget itself belongs to the caller, but the decision to
defer and the future selection of work use this shared contract. Backends must
not maintain a second, diverging list of skipped units.

## Resume

Repository state is authoritative, not chat history. For every resumed run:

1. identify the book deterministically;
2. read current-schema `metadata.json`, `progress.json`, and `source-revisions.json`;
3. verify the active source revision agrees with `metadata.json.source.revision_id`;
4. run corpus preflight;
5. inspect claims and machine review evidence;
6. continue from the first valid non-reviewed operation unless the user requested another bounded scope.

Do not silently infer an old workspace into a supported shape. Invalid or incomplete durable state blocks mutation and must be converted or repaired explicitly outside the runtime.

## Failure and recovery

- Translation failure or failed `accept-translation` leaves the unit unadvanced.
- `CORRECTIONS_REQUIRED` or missing/stale review evidence leaves the unit `translated`.
- Corpus, source-revision, or structural failure blocks literary work.
- A source identity mismatch is never repaired by substituting different bytes.
- An interrupted source promotion remains fail-closed behind its durable recovery marker; recover that transition before admitting literary work or output.
- A later source edition is never copied over the active source; stage and promote a source revision instead.
- A source-promotion recovery marker blocks literary mutation and output until the recorded transition is recovered.
- A rejected compare-and-swap is replanned from a fresh read; never blindly retry a mutation.
- Finalization and build operations must be idempotent or fail closed around ambiguous partial state.

## Finalization and output

Before declaring a book complete, verify every intended unit is present in reading order, every unit is `reviewed` with current PASS evidence, structural validation succeeds, corpus SHA-256 verification succeeds, shared literary decisions are consistent, and requested output is actually built and checked.

Default Markdown build:

```bash
python scripts/book.py build <book-slug>
```

An unreviewed preview is allowed only when explicitly requested and clearly identified as such. EPUB/final output must be built only from canonical durable state and verified before claiming completion.

Assembly is a pure projection of durable state. A build operation must never translate missing text, reconstruct absent chapters, consult an obsolete workspace, or silently substitute another source. Missing current artifacts are state failures to repair before build. Generated output identity includes the active source revision, so promotion of a later edition makes prior output stale even when every literary unit was safely reusable. Build is a pure projection: it must never translate, reconstruct missing chapters, or consult a legacy repository. Output identity includes the active source revision, so promotion makes prior output stale even when every literary unit was safely reused.

`STATE.md`, `FINAL_QUALITY_GATES.md`, and `REVIEW_REPORT.md` are generated projections; authoritative state remains the machine-readable records and current artifact bytes.

## GitHub API storage

GitHub API storage is a supported durable backend for environments without a local checkout. It preserves the same create-if-absent and compare-and-swap semantics as filesystem storage. GitHub Actions are not required for runtime orchestration.

Transport failures or ambiguous mutations must not be blindly retried. Re-read authoritative GitHub state, classify what actually happened, and replan. GitHub-specific mechanics remain at the storage boundary; Translator and Reviewer contracts stay backend-agnostic.

## Source-linked review evidence

Optional v2 review reports bind exact source/translation excerpts and immutable
finding IDs to the existing review ledger. Same-source follow-up reviews must
explicitly address each prior unresolved v2 finding. See REVIEWER.md for
the evidence contract. Review reports never directly modify translations.

## On-demand Reviewer queue (opt-in)

For long-lived manually opened Reviewer chats use `review-next` instead of
prematurely assigning chapters that have not yet been translated:

```bash
python scripts/book.py review-next <slug> --session-id <unique-reviewer-session> --json
```

The result is an **advisory** `claim`, `work`, `wait`, `complete`, or
`blocked` response, recomputed from accepted translations, live claims,
current review evidence and (when active) the wave manifest. The endpoint
does not spawn chats, create claims, or persist a second queue. On `claim`,
acquire the role-scoped claim with the returned pinned snapshot, **then**
fetch the source/translation and perform independent review. Concurrent
reviewers may receive the same proposed unit; only the winner of actual
claim CAS may work. After release, poll again to pick up another accepted
chapter while translators continue other units. A live wave limits selection
to its assigned chapters and blocks while reconciling.

No implicit PASS, no reassignment of translator work, no edits to globally
shared state by the Reviewer. Existing frozen `wave-next` workpacks remain
valid; the live Reviewer queue is an optional, read-only alternative.

**Live wave Reviewer claim admission:** `review-next` may return a one-chapter
Reviewer assignment without a saved workpack. The normal `claim` admission
accepts it only when that exact unit is inside the ACTIVE wave, the source and
memory revisions remain pinned, the accepted translation is current, review is
still required, the Reviewer session differs from the accepted Translator session,
and the supplied Git/shared-state snapshot matches. Existing CAS and lease
requirements apply. Translator claims still require a saved wave dispatch.

## Explicit workflow-upgrade reuse of unchanged evidence

A book never silently changes its pinned workflow. When the user authorizes an
upgrade, the Orchestrator may preserve existing accepted translations and
historical PASS records **without replaying the entire independent review**
only through the book-local `.workflow/workflow-upgrade-evidence.json` bridge.

The bridge is a separately audited import manifest with schema_version=1,
kind=`adopt-unchanged-historical-translation-and-review`, original/target
40-character Git commit identities, the original sealed book SHA-256, the
pre-upgrade progress/ledger Git blob IDs, and one entry per reused unit.
Each entry records stable unit_id, original source and translation SHA-256,
the canonical JSON SHA-256 fingerprint of the **original** translator
acceptance, and (only if a current historical PASS existed) the original
PASS record ID and canonical fingerprint. Do not add a PASS reference for
unreviewed or rejected units.

The active book metadata must pin the exact target revision. The source
identity must remain unchanged. Old translation acceptance objects retain
their original `workflow_revision` and immutable translator claim details;
old PASS records retain their original reviewer session, contract, and
record ID. Hash-bound bridge verification allows the current workflow to
*reuse the unchanged historical result*, not to pretend that a new Reviewer
session ran. Any mismatching hash, changed artifact, altered record, changed
pin, duplicate unit, or malformed bridge fails closed. A newer review supersedes
historical evidence in the normal way.


## Explicit editorial reopening after a revision migration

For user-approved changes to a previously reviewed translation, the Orchestrator
must not edit a reviewed artifact and relabel its old evidence as current. If the
target canonical workflow includes the generic `reopen-reviewed` command,
prepare a book-local `.workflow/editorial-reopen.json` plan and a separate
`.workflow/workflow-upgrade-evidence.json` bridge for **unchanged** reviewed
units. Both bind the original source hash, original workflow revision, exact
target workflow revision and pre-upgrade progress/ledger Git blob identities.

The editorial plan has `schema_version=1`,
`kind="reopen-edited-reviewed-units"`, `book_slug`,
`source_workflow_revision`, `target_workflow_revision`,
`source_book_sha256`, `baseline_progress_blob_sha`,
`baseline_ledger_blob_sha`, and a `units` array. Each unit entry has
`unit_id`, `source_sha256`, `original_translation_sha256`,
`candidate_translation_blob_sha` (Git blob SHA-1, **not** a text SHA-256),
and `original_pass_record_id`. The bridge covers every other unit exactly.
Obtain these identities from actual pre-upgrade repository state. Do not
fabricate or backfill historical evidence.

Perform a read-only check first:

```bash
python scripts/book.py reopen-reviewed <book-slug> --dry-run
```

After confirming no active claims, finalized-output/source-promotion marker,
wave, or conflicting operation, apply the same command without `--dry-run`.
It checks every unit's source, accepted hash, most recent historical PASS,
candidate blob, unchanged PASS adoption, and exact baseline before one
compare-and-swap update to `progress.json`. Selected units become
`extracted` and lose **only** the stale `translation_acceptance`; the
append-only review ledger and source are untouched. A second invocation fails
closed because the baseline has changed.

For each reopened unit, the normal Translator claim and
`accept-translation` must accept the exact edited candidate, and a different,
independent Reviewer must compare source and translation and record a fresh
PASS before `accept-review` restores `reviewed`. The old PASS is historical
and never automatically satisfies the new candidate. Do not run final EPUB
until the entire book is back to current PASS and canonical validation passes.

Migration must be explicit, isolated to the chosen book, inspectable in Git
history, and validated with canonical status/validate/corpus verification
before an Auto job is unblocked. Do not delete the historical ledger or
relabel old claims as new claims. Any glossary inconsistencies documented by
earlier audits remain separate quality obligations and must not be silenced
by reusing historical PASS. Correct affected text or decisions with a
targeted source-grounded check; do not blindly redo every chapter and do
not confuse migration reuse with fresh literary review.

### Adaptive provider recovery in Auto

Retain the durable 5/15/30 minute, 12/24 hour backoff and total model-call cap. Repeated potentially size-related provider failures (transport, 408/504, or slow 5xx) are scoped to the failed unit and role, not literary evidence. Auto may reduce structural translation batches, isolate correction findings, or use bounded marker-aligned review with smaller deterministic partitions. A rate-limit or rapid 5xx alone does not shrink work. Persist safe request-size, duration, route label and token counts, never credentials or literary excerpts. Preserve accepted partial review evidence and source/target hashes; do not regenerate completed parts or infer PASS. Fallback route remains optional and configured by the operator. No book workflow revision changes.

### Bounded Auto throughput policy

With `BOOK_TRANSLATOR_CONTINUE_CORRECTIONS=on`, unsafe patch findings are isolated against the exact rejected record and target hash while other independent patches are staged. No isolated finding is resolved or waived; the corrected artifact still needs independent review. The optional `OMNIROUTE_ORCHESTRATOR_MODEL` can advise once per record whether to isolate or batch the remaining findings, with a durably reserved call and an allowlisted response; failure falls back to ordinary scheduling. No model chooses arbitrary Git commands, lifecycle transitions or attention overrides. The canonical resume resolver remains the only admission authority. `BOOK_TRANSLATOR_INCREMENTAL_REVIEW=on` uses a source-stable marker planner for new stages, preserves old planner revisions, and remembers smaller provider-recovery targets scoped to source hash. Only clean byte-identical windows can be reused after canonical evidence and shared-state checks. `--batch` runs up to five canonical checkpoints in a single Actions lane, with a ten-minute soft start gate and fresh processes; remote changes stop batching. Every paid call and every result remains durably checkpointed. Existing book pins are unchanged.

With `BOOK_TRANSLATOR_QUEUE_BUDGET=on`, two different canonical rejected artifacts with at least one accepted correction and a worsening severity score can enter the existing attention queue earlier, but only when at least ten observed review/correction responses cost 20 minutes or more and untranslated units remain. An optional model can recommend continuing or deferring once per current review; the pinned CLI owns the actual transition. Existing hard review/correction limits and operator overrides remain authoritative. This is not arbitrary queue reordering or automatic attention reopening. Large reviewer prompts can be partitioned proactively based on observed slow failures, subject to safe marker alignment. `execution_metrics` distinguishes observed provider response counts/duration from accepted translation, correction, and review operations, measured from its first observed event; historical book statistics are not invented.

## Revision-scoped quality decisions

Use `docs/QUALITY_CONVERGENCE.md` for editorial dispute adjudication and finite
correction strategies. The canonical review validator owns admission; an
adjudicator is independent of both translator and initial reviewer and does not
promote state. All genuine unresolved errors still require correction and review.
