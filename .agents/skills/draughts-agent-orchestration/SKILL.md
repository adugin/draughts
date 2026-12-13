---
name: draughts-agent-orchestration
description: Планирование совместной работы агентов DRAUGHTS при нескольких независимых задачах, разделение файлов и проверка результата.
---

# Coordination in DRAUGHTS

Use the project roles in `.codex/agents/` for the domains in `AGENTS.md`.
Use the session model by default. For strategic or root-cause work, allow
time for careful reasoning and review assumptions. Give mechanical tasks
a short brief and concrete acceptance tests. Respect the session's concurrency
limit and delegate only within the current request.

## Parallel vs sequential

### Parallel
Use when tasks touch DIFFERENT files:
- Module moves (controller → app/) + ai.py split → no conflicts
- PDN writer + board editor + opening book → different packages
- Puzzle trainer + UX polish + blundering → different features

### Sequential (wait for one to finish before spawning next)
Use when tasks touch the SAME files or have data dependencies:
- SearchContext extraction → THEN ai.py split (depends on ctx)
- PO analysis → THEN implementation (depends on decisions)
- Bug fix → THEN test that verifies the fix

### Wave pattern (what worked best)
```
Wave 1: Research (PO + Module Audit + DB Collector) — 3 parallel
Wave 2: Foundation refactoring — 2 parallel (different file sets)
Wave 3: Feature implementation — 3 parallel (PDN + headless + tactics)
Wave 4: More features — 2 parallel (AI changes + UI changes)
Wave 5+: Continue in waves of 2-3 parallel agents
Final: QA audit (elite-qa, comprehensive)
```

## Prompt structure for sub-agents

### What makes a GOOD agent prompt:
1. **Context block** — project path, branch, what to read first
2. **Mission** — specific deliverables, not vague goals
3. **Constraints** — what NOT to touch, time budget, model limits
4. **Validation** — exact commands to run (pytest, ruff, head2head)
5. **Commit instructions** — message format, when to push
6. **Budget** — wall-clock minutes, prevents runaway agents

### What makes a BAD agent prompt:
- "Fix the code" (no acceptance criteria)
- "Make it better" (no measurement)
- "Do whatever you think is best" (no constraints → chaos)
- Prompt > 2000 words (agent loses focus on the important parts)

### Template that worked:
```
You are doing X for the DRAUGHTS project.

## Context
- Project: path, branch
- Read: specific files for context

## Mission
### Task A — <name>
<what to do, acceptance criteria>

### Task B — <name>
<what to do, acceptance criteria>

## Validation (mandatory)
1. pytest → all green
2. ruff → clean
3. specific smoke test

## Commits
Leave Git operations to the main agent unless explicitly assigned.

## Budget
N minutes.

Start by reading <file>.
```

## Anti-patterns learned

### 1. "Improve everything" agents
❌ Spawned agent to "improve AI and find weaknesses" without specific
   acceptance criteria. Agent ran for 2 hours, produced a report,
   but the report wasn't actionable.
✅ Better: "Run 10 games at depth 5, measure blunder rate, compare
   with baseline, report specific positions where AI blundered."

### 2. Agents modifying the same file
❌ Two agents both editing `main_window.py` → merge conflicts, one
   agent's work overwritten.
✅ Better: sequence them, or split the file first.

### 3. Agent not clearing state
❌ Agent ran head2head but forgot `ai._default_ctx.clear()` between
   games → TT pollution → wrong results.
✅ Better: include state-clearing in the validation instructions.

### 4. Trusting agent's self-reported numbers
❌ Agent said "improvement confirmed" but used only 20 games (CI too
   wide). Actual improvement was noise.
✅ Better: require 60+ games or SPRT with explicit H0/H1.

## Orchestrator responsibilities

The orchestrator (main chat) should:
1. **Plan waves** — which agents can run in parallel
2. **Write precise prompts** — not delegate prompt-writing
3. **Verify results** — run pytest yourself after agent completes
4. **Track state** — use the task plan to know what's done/pending
5. **Integrate** — review each diff and keep Git operations with the main
   agent under the repository workflow. Never let agents push independently.
6. **Stay lean** — request summaries, reproduction steps and measured results.
