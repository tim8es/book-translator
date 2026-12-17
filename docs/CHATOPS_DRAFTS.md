# ChatOps translator drafts

`draft-save` checkpoints one **unaccepted** complete Markdown source block and its
draft translation. Use the existing queue and exact book workflow revision. Only
the existing executor, with a current matching translator claim, can commit the
draft and its receipt. Drafts don't change progress, the accepted chapter,
reviews, EPUB inputs, claims, scheduling, glossary, or style decisions. Use
normal full-chapter acceptance and independent review as before.

Use the usual envelope (`schema_version: 1`, `request_id`, `book_slug`,
`workflow_revision`, `operation: "draft-save"`, `chapter`, `session_id`) plus:

- `source_sha256`: SHA-256 of exact extracted chapter bytes.
- `source_block_start`: zero-based **byte offset** in those bytes, not chapter
  number, paragraph ordinal, or character offset. Determine it from the exact
  source artifact; do not reuse an ordinal from a review or an agent's notes.
- `source_block_sha256`: SHA-256 of that complete Markdown block. Blank lines
  (LF or CRLF, allowing spaces and tabs) split blocks; a single internal newline
  is part of the same block. The final line ending is excluded, as is the
  paragraph separator. Neither source Markdown nor inline markers are normalized.
- `claim_sha256`: SHA-256 of the current claim file, including its line ending.
- `translation` and `translation_sha256`: nonempty UTF-8 draft (at most 64 KiB)
  and SHA-256 of the exact UTF-8 bytes.

Example: exact extracted bytes `b"# Heading\n\nLine one\nLine two\n\nLast\n"`
contain the block `b"Line one\nLine two"` starting at offset 11. Hash those block
bytes to identify it. Arbitrary slices of one paragraph are not accepted.

On an `ok` receipt, retrieve its relative `result.draft_path` from the same
verified Git commit, under `books/<slug>/`. A replacement translator can list
`.workflow/drafts/<unit_id>/<source_sha256>/` on the current branch and use the
draft only if stored source and workflow hashes still match; verify its draft
hash and reread chapter context before reusing it. The same block and payload
submitted under a new valid claim returns `already-saved`. Different payload at
the same checkpoint conflicts rather than overwriting. Correction can be
incorporated into the normal full-chapter submission.

This is not a publication boundary: both the request and the draft file are
retained in Git history. Use only workspaces authorized to hold the relevant
literary content. For a public rehearsal, use synthetic text only.
