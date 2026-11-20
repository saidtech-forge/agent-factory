<!-- Copyright (c) 2026 Mahmoud Said Hassan. All rights reserved. -->

# Context Economy layer — Agent Factory + Mahmoud OS

Scope: everything that happens before a request reaches an LLM provider (and right after it), so tokens, cost and context stay minimal without lowering quality, plus the fixes for slow multi-step flows. Read-only design; no repository was changed.

Diagram: [context-economy-diagram.html](context-economy-diagram.html) (PNG: [context-economy-diagram.png](images/00-diagram-overview.png)).

## 1. Bottom line

1. **Agent Factory pays for input, not output.** In the only real run data (sandbox, 39 priced or tokenised attempts) output was 1.1% of prompt tokens. 65% of prompt tokens went to the implementer. Context size, prefix reuse and runtime choice are the levers. `max_tokens` is not.
2. **The biggest measured waste is not the LLM.** 36.5% of AF prompt tokens and 71% of agent seconds went to attempts that failed for environment reasons (sandbox, git lock, timeouts). Deterministic preflight and fast-fail come first.
3. **Mahmoud OS has no production usage yet.** The production DB has 0 runs, 0 providers and 0 reservations. Its prompts are 72–448 tokens, which is below the providers' cache minimums. Provider caching only pays once context packs exist. Parallel council rounds and server-side rules pay today.

Abbreviations for paths: **AF** = `agent-factory/src/agent_factory/` (origin/main `2602d42`; PR #19 = `feat/council-runner` `4b580d8`; PR #18 = `feat/mos-connector` `e245134`). **MOS** = `Mahmoud-OS/services/api/src/dynamic_factory/` (origin/main `c5fb60e`). **WEB** = `Mahmoud-OS/apps/web-mahmoud-os/src/`. Both local checkouts were behind origin (AF by 36 commits, MOS by 570), so I scanned `git archive origin/main` exports, not the working trees.

## 2. Baseline: what was measured and from which data

| Source | What it contains | Used for |
|---|---|---|
| `D:/VS Code Projects/agent-factory-sandbox/.forge/state/forge.db` (opened read-only, `mode=ro`) | 8 tickets, 41 attempts, 278 events, 2026-11-18. Runtimes: claude, codex, hermes, opencode. Schema predates JEV (no `jev_decisions`, no `cost_usd` column; usage JSON per attempt) | All AF numbers below |
| MOS production DB (`mahmoud-os-db-1` on the VPS, `BEGIN READ ONLY`, aggregates only) | 0 runs, 0 attempts, 0 providers, 0 reservations, 0 bridge requests, 3 council sessions with no provider events | Shows there is no MOS usage to baseline yet |
| MOS local preview DB (`mos-preview-db-1`, QA data, read-only) | 23 runs, 39 attempts (4 LLM), 3 councils (7 completed provider calls, model `glm-5.3-flash`), 9 bridge requests, 9 conversations | MOS prompt sizes and council latency. **QA traffic, not representative** |

Scripts and raw outputs (scratch dir, pruned after 24 h): `cache/scratch/ce/af_baseline2.py`, `af_baseline2.txt`, `mos_baseline2.sql`, `mos_baseline_preview.txt`, `mos_baseline_prod.txt`.

**Token normalisation (needed because the CLIs report differently).** Claude CLI `input_tokens` excludes cache tokens, so prompt = input + cache_read + cache_write. Codex and Hermes `input_tokens` already include cached tokens. Evidence: Hermes attempt 16 reports 71,594 = 46,259 + 25,327 + 8. Today AF stores these numbers raw and never normalises them (gap j).

| AF measurement (sandbox) | Value |
|---|---|
| Prompt tokens / output tokens, all attempts | 3,749,638 / 40,314 (output = 1.1%) |
| Cache-read share of prompt tokens | 80% overall: claude 83%, codex 83%, hermes 73%, opencode 6% |
| Prompt share by role | implementer 65.0% (avg 243,560 per attempt), triager 13.2%, planner 6.8%, signer 6.5%, reviewer-correctness 6.1% |
| Prompt tokens for one read-only review/sign step, by runtime | claude 13,107–28,177 · hermes 24,779–27,060 (warm) · codex 86,442–89,696 |
| Same role, same runtime, cold vs warm runtime prefix | Hermes signer attempt 26 (cold: 24,775 cache-write) $0.0729 vs attempt 41 (warm: 15,902 cache-read + 9,590 write) $0.0330, **−55%** |
| Forge-written part re-sent as a cache write on each reviewer/signer call (Hermes) | 8,902–11,154 tokens per call (attempts 35, 36, 40, 41) |
| Attempts that produced no progress (environment causes: sandbox read-only, git `index.lock`, uv missing, read-only violation, 180 s timeouts, interrupts) | 9 of 41 attempts. The 7 that reported usage hold **1,369,516 prompt tokens (36.5%)**. They took **1,952 of 2,764 agent seconds (71%)**. |
| Clean landed ticket (T3, T8, Hermes, 5 steps) | 241,564–296,303 prompt tokens, $0.22–$0.24, agent time 94–103 s |
| Wall clock vs agent time | T3: 135 s wall / 103 s agent. T8: 726 s wall / 94 s agent; the landing check polls every 5 min |
| Calls a rule or an exact cache could have answered | **Exact cache: 0 of 41.** Every input was distinct, and a fresh nonce makes every prompt unique anyway. **Rule: not measurable**, because the DB predates JEV recording. Candidate for an owner decision only: 6 signer calls (15% of attempts, $0.28 = 13% of reported cost) re-judged single-reviewer PASSes on low-risk tickets |

| MOS measurement (preview QA data) | Value |
|---|---|
| Council prompt tokens per call | opinions avg 72, critiques avg 130, synthesis 448. Output 477 / 633 / 1,185. **Output-dominated, the opposite of AF** |
| Council latency, 2 seats, 5 sequential calls (council `a49ad24e`) | 2.8 + 3.3 + 4.6 + 2.9 + 6.7 = **20.5 s** |
| JEV conversation turns answered without a model | 6 of 9: 3 `knowledge` and 3 `planned`. 3 went `quick` (LLM) |
| Repeated inputs | bridge 9 requests → 5 distinct; conversation user turns 9 → 5 distinct (QA repeats; real traffic unknown) |

## 3. Gap table

Status: **E** = exists, **P** = partial, **M** = missing, **—** = not planned.

| Layer | Agent Factory | Mahmoud OS | Proposed change |
|---|---|---|---|
| a Intake normalise + hash | **P**: route snapshot hash `AF ext/jev.py:294-296`; fallback prompt sha `AF ext/engine.py:636`; skill sha `AF ext/skills.py:311` | **M**: bridge stores raw text only `MOS bridge/models.py:28`; conversation turn recorded raw `MOS conversations/routes.py:184-197` | One `normalise()` (lower-case, collapse whitespace, strip volatile ids/timestamps) + `key = sha256(kind, normalised input, context_version, model, toolset)` in both systems |
| b Deterministic first | **E**: 8 rule tables, zero model calls, LLM fallback only for low-impact decisions and capped `AF ext/engine.py:2-12, 458-481, 612-632`; template matcher `AF ext/jev.py:194-213`; caps $0.05/call, $1/day `AF ext/settings.py:124-127` | **P**: JEV route rules run in the browser `WEB engage-model.ts:20-26` and are not recorded with a rule id; bridge classifier tries keywords, then Ollama `MOS bridge/classifier.py:84-117` | MOS: move the route rules into an API rule table using AF's semantics (first-match / strictest, recorded `rule_id`, replay). The UI only displays the result |
| c Exact result cache | **M**: only verify-per-head `AF land.py:98-106`, `lru_cache` on git `AF gitops.py:243`, skills index rewrite-on-change `AF ext/skills.py:351-365` | **M**: Redis only for queue + rate limiter `MOS redis_client.py:1-6`, `MOS runs/queue.py:82-100`; DB cache for GitHub API data `MOS projects/github.py:34` | AF `step_cache` (SQLite) for read-only roles. MOS Redis cache for JEV quick answers and knowledge lookups. Never for write steps or actions |
| d Semantic cache | **—**: "No embeddings or semantic search in v1" `AF docs/design/council-skills-groups-jev.md:52` | **M** | MOS only (pgvector + local embedding model), per project, read-only answers, high threshold |
| e Memory: working | **P**: tickets/events/attempts + per-step artifacts `AF state.py:57-101`; artifacts are full texts | **P**: conversations stored `MOS conversations/models.py:14-91`, but JEV answers are single-turn `MOS jev/routes.py:134-141` | Structured task-state JSON (goal, decisions, open items, file targets) instead of transcripts |
| e Memory: episodic | **E**: `jev_decisions` with inputs, rule, cost `AF state.py:191-206`; `council_seats` `AF state.py:162` | **P**: council history JSON `MOS workspace/execution.py:36-50`; usage per attempt `MOS runs/engine.py:70-80` | Read by k (flywheel) and by f as references, not pasted |
| e Memory: semantic | **M**: no codebase index (only `skills_index` `AF state.py:138`) | **P**: notes with literal substring search `MOS knowledge/routes.py:79-80, 132`; `code_maps` (import graph) exist but are not used by prompts `MOS library/models.py:56-66` | Symbol index + file summaries keyed by content sha, updated on push |
| e Memory: procedural | **E**: skill ranker + delivery caps `AF ext/skills.py`, `max_chars` 24k / 8k per skill `AF ext/settings.py:89-91` | **P**: skills are catalog rows only `MOS catalog/models.py:42` | MOS delivers ranked skills the AF way |
| f Context compiler | **P**: role-scoped artifact list `AF roles.py:434-468`; diff capped at 60,000 chars, logs tail 8,000 `AF roles.py:59-60, 419-421`; no token budget, no summaries | **M**: LLM node appends upstream outputs raw `MOS workflows/engine/nodes.py:114-121`; council critique gets all peer opinions and synthesis all opinions + critiques `MOS workspace/execution.py:328-361` | Per-step token budget; diff hunks + file list; summaries of older artifacts; IDs instead of pasted content |
| g Prompt layout / provider caching | **P**: CLIs cache their own static prefix (80% cache-read share). A per-call nonce `AF roles.py:517` used in every data block `AF roles.py:398-401`, plus the persona placed right after the role template (PR #19 `roles.py` `build_prompt(persona=)`), makes every byte after the role template differ between calls | **M**: Anthropic payload sends `system` as a plain string with no `cache_control` `MOS providers/client.py:277-292`; cache usage fields not parsed `MOS providers/client.py:170-181, 294-304` | Stable shared pack first, role/persona delta last. MOS: `cache_control` breakpoints once prompts reach the minimum |
| h Model router | **P**: weight per role from the route `AF ext/jev.py:220-231, 503-515`; group member by tier, `light` → cheapest `AF ext/groups.py:169-200` | **P**: JEV uses the caller's first provider by name and its default model `MOS jev/routes.py:71-76, 118`; council seats picked by the user `MOS workspace/execution.py:170-178` | Step-type router (classify / extract / review / generate) with escalation on invalid or low-confidence output |
| h Output caps / structured output | **P**: no output cap in CLIs, 30-min timeout `AF roles.py:58`; VERDICT line validated, one retry `AF agent.py:422, 465` | **P**: max_tokens capped `MOS jev/routes.py:93-95`, `MOS jev/schemas.py:18`; truncation detected `MOS providers/client.py:26-29`; classifier parses free-text JSON `MOS bridge/classifier.py:125-148` | JSON-schema outputs for classify/extract; keep the caps |
| i Budget guard | **E**: preflight + per-attempt reservation `AF ext/budget.py:156-194`; council estimate/trim `AF ext/council.py:762-815`; MOS reservation from AF in PR #18 `connectors/mahmoud_os.py:420-463`. Gap: the priced cost ignores cache tokens `AF ext/budget.py:78-85` | **E**: reserve/consume/release `MOS allowance/service.py:105-205`; council reserves the 2N+1 ceiling first `MOS workspace/execution.py:197-206`; JEV and council spend from the personal ledger `MOS jev/routes.py:112-148`. Gap: units are calls, not tokens `MOS allowance/models.py:24-26` | Token-accurate meters (P1); token-weighted units (P3) |
| j Post-call: output cache, incremental, telemetry | **P**: usage + `cost_source` per attempt `AF ext/budget.py:71-89`; completed steps never re-run (state machine); no latency or cache-hit rollup | **P**: completed nodes reused on resume `MOS runs/engine.py:712-719`; Prometheus has HTTP/run series only `MOS metrics.py:23-50` | Normalised usage record + `forge budget --by-step` + MOS token/cost/cache/latency metrics |
| k Learning flywheel | **E**: proposals from fallback/default/owner decisions `AF ext/engine.py:905-961`, `forge jev report` `AF ext/engine.py:1083-1092`, adoption check `AF ext/engine.py:964-970` | **M**: routing decisions are not recorded | MOS decision log + report reusing AF's grouping |
| Speed: parallel / stream / batch | **P**: reviewers in parallel `AF orchestrator.py:567-568`; council seats in parallel (PR #19 `ext/council_run.py:851`); tickets `concurrency = 1` by default `AF config.py:359`; landing polls every 5 min `AF land.py:30, 74`; no batching | **M**: council fully sequential `MOS workspace/execution.py:320-363`; run engine walks nodes one by one `MOS runs/engine.py:712`; one client per provider `MOS providers/registry.py:25-47` whose lock spans the whole HTTP call `MOS providers/client.py:190-265`; streaming refused `MOS providers/client.py:186-187` | See section 5 |
| Speed: CI test selection | **M**: verify runs every configured command each cycle `AF verify.py:151` | **P**: CI path filters `Mahmoud-OS/.github/workflows/changed-areas.yml` | Test-impact selection for verify cycles; full suite stays at landing |

## 4. Pipeline design (in order)

Each layer has the same shape: decision rule → owner → store → invalidation → quality guard. Ownership: AF runs locally without MOS. MOS hosts the shared stores when the PR #18 connector is on, and AF falls back to local SQLite when it is off.

| # | Layer | Decision rule | Owner (component) | Store | Invalidation | Quality guard |
|---|---|---|---|---|---|---|
| a | Intake normalise + hash | Always. Build `request_key` and `context_version` (= sha of the rules snapshot, skills lock, notes/index version and route sha). | AF new `ext/context.py`, called from `agent.py` `_attempt_slot`; MOS `bridge/service.record_request` | Key stored on the attempt / bridge row | n/a (pure) | Normalisation never drops numbers, paths or negations. Golden tests on normalised forms |
| b | Deterministic first | A rule decides → return the value with its `rule_id`; no LLM. Low-impact + no rule → one capped router call (existing). Safety → strict default or owner, never a model (existing `AF ext/engine.py:626-627`) | AF `ext/engine.py` (as is); MOS new `jev/rules.py` with the same semantics and decision log | Rule tables (TOML in AF; DB/TOML in MOS) | Rule snapshot sha frozen per ticket (AF `ext/jev.py:323-324`); MOS keeps `rule_version` (already on `conversations`, `MOS conversations/models.py:34`) | Replay (`forge jev replay`) must reproduce every recorded rule decision; a MOS equivalent test |
| c | Exact result cache | Only for **read-only, idempotent** steps: AF triager / planner / reviewers / signer / router / skill-ranker with `capability = read-only`; MOS JEV `quick` and `knowledge` answers. Hit → return the stored artifact and record `decided_by=cache` | AF new `step_cache` table in `state.py`; MOS Redis (TTL) + Postgres row for audit | `key = sha256(role, role_template_sha, persona_sha, skills_sha[], request_key, artifact_shas[], diff_tree_sha, runtime, model, capability_args)` | Any input sha changes the key; TTL 24 h (MOS); entry dropped on reroute or a rules-sha change | Never cache `write` capability, actions, approvals, or budget decisions. A cached verdict is shown as "from cache" in decisions.md / UI. `--no-cache` per ticket. Weekly 5% re-run of hits, comparing verdicts |
| d | Semantic cache (MOS) | Only for `quick` read-only answers with no tool use, same project, cosine ≥ 0.92 and the same `context_version`. Hit → answer + "similar question answered on DATE" | MOS `jev/semantic_cache.py` | pgvector table (project_id, embedding, answer, sources, context_version) using a local embedding model (Ollama) | Source note/version change or rules change; TTL 7 days | Never for actions, safety, approvals, money or anything person-specific. The user can force "ask the model". Sampled hits are re-answered and diffed. The threshold is tuned from measured false-hit rate, not assumed |
| e | Memory tiers | f pulls from tiers by reference; raw transcripts never enter a prompt | — | **Working**: structured task-state JSON per ticket / conversation (goal, constraints, decisions, open questions, file targets). **Episodic**: `jev_decisions`, attempts, council ballots, MOS runs. **Semantic**: project facts (notes), symbol index + per-file summary keyed by content sha. **Procedural**: skills (AF `skills_index`; MOS catalog) | Working: rewritten each step. Semantic: per file content sha on push. Procedural: skills lock sha (exists) | Summaries carry the source sha and path, so f can cite or expand them; a stale sha is never served |
| f | Context compiler | Per step type a token budget (start: triage 6k, plan 12k, review 16k, sign 10k, council seat 10k, JEV quick 2k; tuned from telemetry). Fill by rank: task state → rules/route facts → diff hunks for touched files → file summaries → older artifacts as summaries → references (ids) for the rest | AF `ext/context.py` replacing the raw parts of `roles.build_prompt`; MOS `workflows/engine/context.py` used by `complete_llm_node` and council | Reads e; writes `context_pack` (sha + manifest) per attempt | Pack sha in the cache key (c) | The agent can still read files (read tools stay), so summaries never hide code. The manifest is logged for audit. Pass criterion: verdict agreement ≥ 95% on replayed past tickets before switching |
| g | Prompt layout for provider caching | Order: (1) static (role template, tool rules); (2) slow (project rules, skills); (3) **shared ticket pack** (request, triage, plan, diff); (4) dynamic role or persona delta + reminder. Council: one pack for every seat, persona last; synthesis reads seat **summaries** (verdict, scope, 5 bullets), not ballots | AF `roles.build_prompt`; PR #19 `ext/council_run.py` round 2; MOS `providers/client.py` (`cache_control` on system + pack blocks; up to 4 breakpoints [1]) | Provider cache (Anthropic 5-min default TTL [1]; OpenAI automatic prefix caching ≥ 1,024 tokens [2]) | Provider TTL; pack sha | **Nonce:** derive it per ticket-cycle with an HMAC over (ticket, cycle, local secret), so it is stable across the calls of one fan-out and still unguessable to the requester. **Persona after data** reverses design 7.3.3's "persona before data" and needs an owner decision; the untrusted data stays fenced either way |
| h | Model router | Step type → smallest capable tier: classify / extract → local or small model (Ollama, light member); review / sign on low risk → light tier with the lowest measured prompt floor; implement / plan → standard / heavy. Escalate one tier on an invalid artifact, low self-reported confidence, or a reviewer disagreement; never downgrade safety | AF `ext/groups.py` select_member + JEV weights (exists); MOS new `providers/router.py` used by JEV / council / nodes | Member table with measured `avg_prompt_tokens`, cost, p50 latency | Recomputed from telemetry weekly | High-risk / security floors stay (AF `ext/jev.py:226-230`). JSON-schema outputs for classify/extract; `max_tokens` capped per step type (MOS exists) |
| i | Budget guard | Reserve the estimate before the call, then consume the actual or release. Refuse → needs-owner / 429 (exists). Council and JEV spend from the personal ledger (owner decision, exists in MOS) | AF `ext/budget.py`; MOS `allowance/service.py`; PR #18 maps USD → units | Ledgers | Window end | Estimates come from telemetry (j), not constants. Fix the AF priced path to count cache read/write at their own rates |
| — | LLM provider | Online calls for interactive steps. Non-urgent work (report summaries, file summaries, digests, `jev report` clustering) goes to the Batch API, −50% [3][4] | — | — | — | Batch work is never on a request's critical path |
| j | Post-call | Store the artifact under its input key (feeds c). Incremental regeneration: re-run only the steps whose input shas changed (AF already skips completed phases; extend to council re-sittings and reroute re-reviews). Telemetry per step: prompt / cache-read / cache-write / output tokens (normalised), USD, latency, cache hit, decided_by | AF `state.py` attempts + new `usage_norm` JSON; `forge budget --by-step`; MOS `metrics.py` counters + histograms | attempts / Prometheus | — | Telemetry fields come from provider usage, never estimated silently (`cost_source` kept) |
| k | Learning flywheel | Weekly: `forge jev report` groups fallback / default / owner decisions and prints pasteable rules (exists). MOS: the same report over its decision log. The owner adopts a rule by PR; the next request exits at b | AF `ext/engine.py` (exists); MOS new `jev/report.py` | Decision logs | Adopted rule ids are detected and not proposed again (`AF ext/engine.py:964-970`) | Rules land only by owner PR; `replay` must still pass |

## 5. Speed plan

| Slow step (evidence) | Fix | Expected effect (basis) |
|---|---|---|
| Environment failures before useful work: 1,952 of 2,764 agent s (71%). 180 s timeouts ×2 on a free model, a 1,162 s interrupted triage, codex blocked 117–188 s per attempt (sandbox DB) | **Deterministic preflight** before each paid attempt: worktree writable, `.git` lock free, verify tools present, runtime reachable (reuse the `doctor` checks). Fast-fail timeout per weight (light 120 s). Infra failure → next group member, never the same one | Removes the failure classes seen. Their share in steady state is unknown, because the sandbox was a bring-up run. Metric: wasted-attempt share per run |
| Landing poll granularity 5 min `AF land.py:30`: T8 726 s wall vs 94 s agent | Adaptive poll (30 s → 5 min backoff) or `gh pr checks --watch` / webhook from MOS | T8-like waits shrink to CI time + ≤30 s (estimate from the measured gap) |
| Ticket concurrency 1 by default `AF config.py:359` | Recommend 2–3 for projects with independent tickets (worktrees already isolate) | Near-linear throughput for independent tickets (estimate) |
| Implementer: avg 66 s, max 188 s, 65% of prompt tokens | Context compiler (f): plan names target files/symbols; hunks instead of the whole diff; `--max-turns` cap per weight | Fewer tool-loop turns. Measure tokens/turn before/after; no number claimed |
| triage → plan serial on small tickets: 45–55 s of ~100 s agent time (T3, T7, T8) | For JEV templates `size in [xs, s]` and `risk = low`, start the planner speculatively in parallel with triage; discard on decline or high risk | ~20–30 s per small ticket (measured planner time). Cost: one wasted plan per decline (T6-like, 1 of 8) |
| Reviewers ‖ already; signer waits for reviewers by design | Keep. Warm the prefix: launch reviewers within one TTL window so the shared pack is read, not written, by every call after the first | Measured cold→warm on the same role: −55% call cost (attempts 26 vs 41) |
| MOS council strictly sequential: 20.5 s for 2 seats / 5 calls (preview) | `asyncio.gather` per round (opinions, then critiques), synthesis last. Narrow the provider lock to the budget check/update (reserve-then-settle) instead of the whole HTTP call `MOS providers/client.py:190-265`; keep per-call allowance consumption ordered | 2 seats: max(2.8, 3.3) + max(4.6, 2.9) + 6.7 = 14.6 s (−29%, computed from measured calls). 5 seats: about 3 round-times instead of 11 call-times (estimate) |
| MOS run engine executes ready nodes one at a time `MOS runs/engine.py:712` | Run each topological level concurrently (nodes with all inputs ready); keep effect-node idempotency keys | Depends on graph width; measure with run wall time |
| MOS no streaming `MOS providers/client.py:186-187` | Stream JEV quick answers to the UI (SSE exists for runs) | Time-to-first-token instead of the full answer (perceived latency) |
| Verify runs every command every cycle `AF verify.py:151` | Test-impact selection for cycle ≥ 2 (changed-file → test map; MOS already path-filters CI in `changed-areas.yml`). Full suite still at landing (`land-verify`) | Measure verify seconds per cycle; no number claimed |
| Non-urgent LLM work on the interactive path | Batch API for report clustering, file summaries, digests (−50% [3][4]); precompute the index on push | Cost halved on that work. Off the critical path |
| Hedging | For light steps with p95 > 2 × p50 (from telemetry), send a second request to another member after p95 and take the first valid one (reserve both; release the loser) | Only where telemetry shows a long tail |

## 6. Phased rollout

P1 = highest measured saving at the lowest risk. Each phase ships as small PRs per repo (owner rules: branch + PR + CI + Codex review).

### P1 — quick wins (no quality-affecting change)

| Task | Files to touch | Tests | Metric that proves it |
|---|---|---|---|
| P1.1 AF deterministic preflight + fast-fail before paid attempts | `AF agent.py` (`_attempt_slot`), `AF doctor.py` (reuse checks), `AF ext/groups.py` (`classify_failure` → next member), `AF roles.py` (timeout per weight) | runtime tests with the fake role agent: read-only worktree, held `index.lock`, missing tool → refused before spawn, no attempt row priced | wasted-attempt share (attempts with no progress / all) per run; target < 5% |
| P1.2 AF lowest-floor runtime for light read-only steps | config guidance + `forge budget --by-member` (avg prompt tokens, USD, p50 s per member) in `AF ext/budget.py`; doctor warns when a light role uses the member with the highest floor | report unit tests on fixture DB | avg prompt tokens per reviewer/signer attempt (baseline 13k / 25k / 87k by runtime) |
| P1.3 Normalised usage + cache-aware pricing | adapters `AF runtimes/{claude,codex,hermes,opencode}.py` emit `prompt_total`, `cache_read`, `cache_write`, `fresh_input`; `AF ext/budget.py:78-85` prices each at its own rate (`price.cache_read_per_mtok`, `cache_write_per_mtok`) | unit tests with recorded usage JSON per CLI (from the sandbox rows) | meter vs CLI-reported cost difference per attempt ≈ 0 for claude/hermes |
| P1.4 MOS usage + metrics | `MOS providers/client.py` parse `cache_read_input_tokens` / `cache_creation_input_tokens` and OpenAI `prompt_tokens_details.cached_tokens`; `MOS metrics.py` counters `llm_tokens_total{kind,call_type,model}`, `llm_cost_usd_total`, histogram `llm_call_seconds` | unit tests on recorded bodies; `/metrics` contract test | dashboards show tokens and latency per call type |
| P1.5 MOS council parallel rounds + narrow lock | `MOS workspace/execution.py` (gather per round; history events keep seat ids), `MOS providers/client.py` (lock around accounting only) | `test/e2e-live/council.spec.ts` with per-call reply delays; allowance consumed = attempted calls; recovery path still releases holds | council wall time p50 (baseline 20.5 s for 2 seats) |
| P1.6 AF adaptive landing check | `AF land.py` (30 s → 5 min backoff; optional `gh pr checks --watch`) | land tests with fake GitHub | landed-ticket wall − agent time (baseline T8: 632 s) |

### P2 — context and caching

| Task | Files | Tests | Metric |
|---|---|---|---|
| P2.1 AF stable prompt layout + per-cycle HMAC nonce; persona after the shared pack (**owner decision**: changes design 7.3.3) | `AF roles.py` (`build_prompt`, `data_block`), PR #19 `ext/council_run.py` | golden prompt tests: byte-identical prefix across reviewers of one cycle; injection tests: fenced data still cannot change role/verdict | cache-read share on calls 2..N of a fan-out (reviewers, council seats) |
| P2.2 AF context compiler with per-step budgets; council round 2 gets seat summaries | new `AF ext/context.py`; `AF roles.py:412-468`; PR #19 `ext/council_run.py:830-839` | replay 20+ past tickets: verdict agreement ≥ 95%, no missed CHANGES | prompt tokens per step type vs baseline |
| P2.3 AF `step_cache` for read-only roles | `AF state.py` (table), `AF agent.py` | hit/miss/invalidation tests; `write` roles never cached | hit rate on reroute re-reviews and council re-sittings |
| P2.4 MOS server-side JEV routing table + knowledge-first + exact cache | new `MOS jev/rules.py`, `MOS jev/routes.py`, `MOS redis_client.py`; `WEB pages/JevWorkspace.tsx` consumes the API route | rule tests, cache key/TTL tests, Playwright: route shown with rule id; cache hit labelled | share of JEV turns answered without a model (QA baseline 6/9) |
| P2.5 MOS `cache_control` breakpoints for system + context pack (active only when the pack ≥ model minimum [1]) | `MOS providers/client.py` `_payload` | payload unit tests; live probe records `cache_read_input_tokens > 0` on the 2nd call | cache-read share per call type |

**P2.1 note (owner decision W8, 2026-11-20 01:26 KSA).** The owner chose option B, verbatim: "Shared data first, persona after (with fenced data + fixed preamble); A/B test it". Implemented in PR #22 behind `[prompts] layout = "persona-first" | "shared-prefix"`, default `persona-first` until the A/B proves the saving: fixed preamble → project rules → shared ticket pack → `FORGE-ROLE` + role template + persona + skills + restated instruction; nonce = HMAC-SHA256(local secret in `.forge/state/prompt-nonce.key`, ticket id, cycle) in both layouts, with every copy of the nonce redacted inside data; council round 2 reads ballot summaries in shared-prefix mode (the summary part of P2.2). Design 7.3.3 of `council-skills-groups-jev.md` records the decision and the replacement guards. Measure with `forge ab prompts --tickets N --runtime R [--source recorded --from <project>]`. First real run (codex, ChatGPT plan so $0, 3 recorded sandbox tickets replayed with their reviews, signoff, diff and branch code, 30 calls): shared-prefix 1.91M vs 2.25M prompt tokens, uncached input 347k vs 349k (−0.4%), cache-read share on calls 2..N 80.4% vs 81.8%, 36.7 s vs 38.3 s mean latency, verdict agreement 12/15. No measurable caching saving on codex: its calls are multi-turn agent loops of 120-250k tokens, and the token difference comes from signers finishing in one turn, not from cache hits. Default stays `persona-first`. Caveat for Anthropic-backed runtimes: Anthropic writes cache entries only at cache breakpoints and reads them at content-block boundaries [1], so a CLI that sends the whole forge prompt as one user-message block cannot get a partial hit on the shared pack; only the A/B per runtime decides.

### P3 — memory, router, semantic cache

| Task | Files | Tests | Metric |
|---|---|---|---|
| P3.1 Codebase index: symbols + per-file summaries keyed by content sha, updated on push (summaries via Batch API) | new `AF ext/index.py` + `forge index`; MOS reuse `library` `code_maps` as the store | incremental: only changed shas re-summarised; stale sha never served | context tokens per implement/review step |
| P3.2 Step-type model router with escalation; JSON-schema outputs for classify/extract | `MOS providers/router.py`, `MOS bridge/classifier.py`; AF router fallback prompt | escalation tests; schema-invalid → escalate once, then owner | share of calls on light tier; escalation rate |
| P3.3 MOS semantic cache (pgvector, local embeddings) | new `MOS jev/semantic_cache.py` + migration | false-hit audit set; never on actions/safety | hit rate and measured false-hit rate |
| P3.4 Token-weighted allowance units | `MOS allowance/*` (units = ceil(estimated USD × units_per_usd), as PR #18 already does on the AF side) | ledger tests | reservation vs actual gap |

### P4 — flywheel across both systems

MOS decision log + `jev report` (reuse AF grouping `AF ext/engine.py:905-961`). Schedule a weekly AF `forge jev report` and send the output to the owner. Metric: LLM-decided share of decisions trending down week over week.

## 7. Risks and quality guards

| Risk | Guard |
|---|---|
| A stale cache answer after the code or notes changed | `context_version` and every input sha sit in the key; TTL; "from cache" label; `--no-cache` |
| A semantic false hit gives a wrong answer | MOS only, read-only answers, high threshold, same context version, sampled re-answers, user override; never actions/safety |
| Summaries hide the detail a reviewer needs | Agents keep their read tools; summaries cite path + sha; replay agreement gate (≥ 95%) before rollout; heavy/high-risk tickets keep full diff up to the existing cap |
| A stable nonce weakens prompt-injection fencing | HMAC with a local secret per ticket-cycle: stable within a fan-out, unpredictable to requesters; existing marker redaction `AF roles.py:398-401` stays |
| Persona-after-data changes the trust layout of design 7.3.3 | Decided by the owner (W8, option B): behind `[prompts] layout`, default persona-first until the A/B proves it; fixed preamble, fenced data with a per ticket-cycle HMAC nonce and full nonce redaction, restated instruction after the data, validator-held persona (design 7.3.3) |
| Parallel council breaks allowance accounting | Reserve the full ceiling first (exists); consume per attempt in order; the lock still covers accounting; the e2e test asserts the unit counts |
| Cheaper runtime lowers review quality | Only for `light` weight (low risk); high-risk / security floors stay `AF ext/jev.py:226-230`; reviewer-disagreement escalates |
| Numbers come from a small sandbox | Every P1 task ships its own metric. Re-baseline after P1.3/P1.4 telemetry and before P2 targets |

## 8. Expected impact (with basis; estimates are labelled)

| Change | Expected effect | Basis |
|---|---|---|
| P1.1 preflight + fast-fail | Up to 36.5% of prompt tokens and 71% of agent time in bring-up conditions; less in steady state (**estimate**) | Measured: 7 usage-bearing failed attempts = 1,369,516 / 3,749,638 prompt tokens; 1,952 / 2,764 s |
| P1.2 lowest-floor runtime for light review/sign | 3.3–6.6× fewer prompt tokens per light read-only step (**measured ratio**, not yet a measured saving) | 86,994 (codex) vs 26,280 (hermes) vs 13,107 (claude) tokens for reviewer-correctness |
| P2.1 stable shared pack | Calls 2..N of a fan-out turn ~9–11k cache-write tokens (1.25× input price) into cache reads (0.1× [1]); up to −55% per call (**hypothesis, verify by A/B**) | Measured: hermes signer cold $0.0729 vs warm $0.0330; per-call forge part written 8,902–11,154 tokens |
| P1.5 MOS parallel council | −29% wall time at 2 seats; larger at more seats (**computed / estimate**) | Measured call times 2.8–6.7 s, 20.5 s sequential |
| P2.4 MOS knowledge-first + exact cache | Unknown until production traffic exists; QA shows 6/9 turns already rule-routed without a model and 4 repeated inputs out of 9 (**not representative**) | Preview DB |
| P1.3 cache-aware pricing | Correct meters: today a configured `price` charges cached codex tokens at the full input rate, and cache reads were 83% of codex prompt tokens | `AF ext/budget.py:78-85`; measured cache share |
| MOS provider caching today | ≈ 0: prompts of 72–448 tokens are below the 512–1,024-token minimums [1][2] | Preview DB + provider docs |

## Sources

[1] https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching — Anthropic: Prompt caching
[2] https://platform.openai.com/docs/guides/prompt-caching — OpenAI: Prompt caching
[3] https://docs.anthropic.com/en/docs/build-with-claude/batch-processing — Anthropic: Batch processing
[4] https://platform.openai.com/docs/guides/batch — OpenAI: Batch API
