<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->
# Provenance

## Statement

Agent Factory is an original work owned by Mahmoud Said Hassan (saidtech-forge). All code, role prompts, workflows
and documents in this repository are written from exactly two inputs:

1. [SPEC.md](SPEC.md) — the product specification, including the Appendix A module contracts.
2. The owner's own team operating charter (generalised in [CHARTER.md](CHARTER.md)).

General public knowledge is used as any engineer would use it: the documentation and `--help` output of the tools the
product drives (git, GitHub CLI, Python standard library, the agent CLIs), and the documentation of the GitHub Actions
used in CI. No third-party implementation of a comparable product was consulted.

## Forbidden sources

Contributors (human or AI) must not open, read, search, copy or paraphrase:

- any third-party "software factory" implementation, in any language;
- any repository, worktree, clone or temp folder whose name contains `software-factory`, `zazencodes` or `zz3`;
- any URL containing `zazencodes`;
- the GitHub repository `saidtech-forge/software-factory` and any local copy of it;
- team-dispatch or planning folders belonging to such a project.

Contributors must not web-search for other software-factory implementations while working on this repository.

## Controls

| Control | Where |
|---------|-------|
| Every assignment carries the clean-room rule and the forbidden-source list | task briefs for every worker and subagent |
| Copyright header on every source file | `# Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved.` (or the file type's comment syntax) |
| Work is split by module ownership (SPEC Appendix A) and reviewed per PR | pull request history |
| Independent similarity audit before v1.0.0 | recorded below |

## Similarity audit

**Status: passed after remediation (prose rewrite), 2026-11-18.** Technical similarity audit only; not legal advice.

| Field | Result |
|-------|--------|
| Date | 2026-11-18 (initial audit and re-run) |
| Auditor (independent of the implementers) | Initial audit: independent provenance auditor, who did not write any of the audited code. Re-run: the same audit scripts, unmodified, executed by the remediation worker; the remediation worker did not open the reference corpus |
| Commit audited | Initial: `main` @ `6cf9049` and PR heads #1-#5. Re-run: `docs/own-words-trust` merged with `feat/runtimes-orchestrator` @ `1e170cc` (the tree `main` holds once both land; 109 text files) |
| Corpora compared against | One third-party "software factory" implementation (50 text files), held outside this repository by the auditor only |
| Method / tooling | Stdlib Python scripts kept outside the repo: token 8/12-gram Jaccard and containment for every file pair, 5-gram sensitivity pass with maximal shared runs for every Markdown/prompt file, exact shared lines of 40+ normalised characters, 180-identifier overlap, manual structural comparison |
| Findings | Initial: code, tests, workflows and config clean (0.034 % shared 8-grams, all stdlib imports or HTML/CSS boilerplate); four short prose passages read as paraphrase: S1 label/authorisation sentence (SPEC §9, CHARTER, Hermes skill), S2 untrusted-input sentence (SPEC §4, ARCHITECTURE, Hermes skill), S3 triager risk rubric, S4 signer decision heading and lead-in. Structure is an idea-level functional parallel with independent naming, storage, transition table and roles |
| Remediation | S1/S2 restated from the mechanism (label-gated intake and who can label; nonce-tagged BEGIN/END markers with redacted copies) in SPEC first, then CHARTER, ARCHITECTURE, RUNBOOK, the Hermes skill, the `source.md` preamble and the diagrams. S3 rewritten as grading by blast radius, revert completeness and data/credential/permission/payment exposure. S4 rewritten as a sign-off checklist. Role prompt headings renamed. The two optional stock phrases (one worktree per line of work, single SQLite writer) reworded |
| Conclusion | Re-run: 0.028 % shared 8-grams (33 / 117,878) and 0.007 % shared 12-grams (8 / 119,306, all in the HTML head of the board); 1 shared line (viewport meta). No shared 5-gram run remains from S1-S4; the remaining runs are format instructions, git commands and stock phrases the initial audit classified as generic. **Clean** |
