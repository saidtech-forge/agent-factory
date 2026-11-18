---
name: feature-discovery
description: Full analysis of any new feature or change idea before it is specified or built. It scans the project for everything the idea touches, checks the idea against a fixed list of 30 dimensions (users, platforms, data, permissions, offline, i18n, security, privacy, edge cases, rollout, tests…), interviews the owner on every open decision, and writes one complete discovery spec that the next step (spec-kit /speckit-specify, a plan, or an implementer) can follow without guessing. Use it whenever the owner brings a new feature, idea, change request or "add X / make Y work like Z", in any project and any stack, before /speckit-specify or any implementation. Also use it when a feature was built but the owner reports it does not do what they expected (re-discovery).
---

# Feature discovery

The owner gives an idea. You turn it into a complete, evidence-based discovery spec. That means you:

- find every part of the system the idea touches;
- cover every dimension in the checklist;
- ask the owner every question that only they can answer;
- leave nothing for the next step to guess.

This works for any project, stack or domain: app, backend, data, infra, docs or business process. Use the project's own words and conventions.

## Rules

- **Evidence before claims.** Every statement about the current system cites a file:line, a doc, a DB query, a log, a commit, or a PR comment. When something is inferred, mark it as an `ASSUMPTION` and either verify it or put it to the owner.
- **Full scan, never samples.** Search all callers, all platforms, all roles and all entry points. "Probably only used here" is not allowed.
- **Never invent the owner's intent.** If a choice changes behaviour, scope, cost, privacy or user experience, it is a question, not a default. Pure engineering choices with a clear conventional answer are decided by you and logged as decisions with the reason.
- **Do not build anything.** The output is the spec. Code comes later, through the project's normal flow (spec-kit, plan, tasks).
- **Use the owner's language and channel.** Ask through the structured question tool (AskUserQuestion) when it is available, with the recommended option first. Use the owner's preferred language (check memory and CLAUDE.md, e.g. Arabic). Never ask in plain text when the tool exists.
- **Delegate the heavy scan.** For any non-trivial idea, run the `feature-analyst` agent (model opus) for the codebase scan and the first dimension pass. Give it the idea, the project root and any known constraints. The agent cannot talk to the owner, so it returns findings plus a question list, and the interview stays with you.

## Process

### Phase 0: Intake (you)
1. Restate the idea in one or two sentences, then list the explicit asks word for word.
2. Find the project's rules and context:
   - CLAUDE.md, CLAUDE.local.md and memory;
   - the constitution (`.specify/memory/constitution.md`), if any;
   - existing specs and plans (`specs/`, `plans/`, `docs/`);
   - the codebase map (Floorplan `query.mjs`, graphify), if present.
3. Decide the depth. A tiny change (one screen, no data, no money, no privacy impact) may use the short form: the same dimensions, one line each. Everything else gets the full form.

### Phase 1: Scan (feature-analyst agent)
The agent maps everything the idea touches and returns findings with evidence:

- entry points and screens;
- APIs and jobs;
- data models and storage;
- permissions, roles and plans;
- platforms;
- integrations and third parties;
- related tests;
- existing specs and decisions;
- similar features to reuse;
- recent history in the area (git log/blame, PRs).

### Phase 2: Dimension pass
Go through **every** dimension in `checklist.md` (next to this file). Give each one a status:

- `covered`: the answer is known, with evidence;
- `decided`: an engineering decision, with its reason;
- `question`: needs the owner;
- `n/a`: with the reason it doesn't apply.

No dimension is skipped silently.

### Phase 3: Interview (you, with the owner)
- **Batching.** Group the questions by impact, at most 4 per question call. Ask the scope and behaviour questions first, then privacy and money, then UX details.
- **Self-contained questions.** Each one says why it matters in one line and offers 2–4 concrete options, with the recommended option first and its reason.
- **Follow-ups.** Do a new round for questions the answers open up. Stop when no blocking unknowns remain, or when the owner says enough. In that case, record what is left as an open question with your default.
- **Record answers.** Write each answer down word for word, with the date.

### Phase 4: Adversarial check
Run one fresh-context reviewer: the `feature-analyst` agent in review mode, or a general agent on opus. Give it the draft spec, not your conclusions, and ask it for:

- missed parts;
- contradictions;
- edge cases;
- abuse and privacy risks;
- untestable criteria.

Verify each claim it makes (see the `receiving-code-review` approach) and update the spec.

### Phase 5: Write the discovery spec
- **Where.**
  - Projects using spec-kit: `specs/<NNN>-<short-name>/discovery.md`, with NNN the next free number, or the existing feature folder for an amendment.
  - Projects with a governed spec process: the gitignored `.local/speckit/<short-name>/discovery.md`.
  - Otherwise: `docs/discovery/<date>-<short-name>.md`.
- **Format.** Use `template.md`. Every requirement has an ID (FR-x) and testable acceptance criteria in Given/When/Then form. Every acceptance criterion maps to at least one test in the test plan.
- **Owner-facing report.** End the turn with a short summary covering:
  - the spec path;
  - counts: requirements, criteria, questions answered, open items;
  - the next step, normally `/speckit-specify` with the discovery file as input, then plan, tasks and implement.

## Done when
- Every checklist dimension has a status.
- No blocking question is left; any non-blocking one has a default and is listed.
- Every requirement has acceptance criteria and a test in the test plan.
- Every touched part from the scan appears in the impact map.
- The adversarial check ran and its valid points are in the spec.
- The owner saw the summary.
