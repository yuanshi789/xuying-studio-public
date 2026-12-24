# Public sample rules

This reference records general structure rules learned from authorized sample material.
It deliberately contains no real scripts, titles, media paths, names, or customer data.
Always verify facts against the current video, subtitles, and workbook instead of treating
these rules as a fixed answer.

## Extraction boundaries

- Keep the three levels distinct: a summary compresses the main conflict, a synopsis preserves motivation and causality, and body text records observable actions, dialogue, and scene changes.
- Do not convert a character's claim, suspicion, plan, or memory into an established fact. Preserve who knows what and when.
- A later character table or event table must not be copied backward into an earlier episode without current evidence.
- A final frame or a single subtitle can show that something is visible; it does not by itself prove identity, intent, or the outcome of an action.
- Events may span episodes or overlap. Describe what happened separately from the resulting change in situation or relationship.

## Notes and source markers

- Standalone source labels, merged-cell annotations, and workbook instructions belong in structured `notes`; they are not narrative content and do not consume episode word budgets.
- A line containing words such as “source” or “note” can still be plot if it appears inside a numbered narrative row. Classify it by position, structure, and meaning rather than by keyword alone.
- Unknown non-empty rows should be surfaced for review instead of silently discarded.

## Replacement-table layouts

- Do not assume that a replacement sheet has fixed columns. Identify the actual headers, merged regions, section boundaries, and row semantics before mapping content.
- A row number is not automatically an episode number; verify explicit episode fields and the surrounding table section.
- Notes, constraints, character settings, event descriptions, and replacement text may coexist on one row. Preserve every value that changes behavior.
- A replacement is a coordinated rewrite of facts, actions, motivations, and downstream references—not a blind name substitution.

## Reproducibility

- Keep original inputs immutable, record content hashes, and store checkpoints separately from source code.
- Public tests use synthetic fixtures. Real media, workbooks, model responses, user data, and internal acceptance evidence must stay outside the repository.
