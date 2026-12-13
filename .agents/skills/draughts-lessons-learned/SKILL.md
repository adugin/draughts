---
name: draughts-lessons-learned
description: Используй при разборе регрессий DRAUGHTS и аудите повторяющихся ошибок поиска, PDN, UI, битовых баз и тестов.
---

# Lessons Learned — Anti-patterns and Hard-Won Knowledge

**When to use:** Consult the relevant sections for regression analysis.
Historical measurements describe earlier builds. Check current behavior
against code and tests, and use AGENTS.md for the measurement protocol.

## Measurement discipline

### "40 games is not enough"
We ran 40-game head-to-head tests and got +53 Elo in one batch,
-53 in the next. Combined 80 games: exactly 50/50. Lesson:
- Use the initial sample and extension criteria from AGENTS.md.
- For SPRT with elo0=0 and elo1=10, verify the harness before relying
  on the verdict. The legacy script loaded a missing single-file OLD
  engine. Estimating variance from a single decisive game could also
  trigger a false stop. Check both imports and one-win/one-loss cases.
  The local fractional-score approximation counts draws as half points.
  Report its assumptions, sample size and stopping rule.
- **Seed bias is real** — always verify by running OLD vs OLD on the
  same seeds before claiming improvement

### "Speed does not equal strength"
History heuristic + smart tiebreak + contempt tuning gave **2.6x
speedup** but **0 Elo gain** in 100-game head-to-head at fixed depth.
Report fixed-depth and fixed-time measurements separately. Check actual
depths, timeouts and game termination reasons. Either mode requires a
match to measure playing strength. A faster search alone proves no Elo gain.

### "Never commit an improvement without numbers"
Added to AGENTS.md as a binding rule. The commit message MUST contain
the SPRT/head2head results. If you can't measure it, it's not an
improvement — it's a hope.

## Eval function traps

### "Changing eval scale breaks everything silently"
Texel tuning changed `_PAWN_VALUE` from 5.0 to 1.9. Everything that
used centipawn thresholds (50, 150, 400) became non-functional.
Game analyzer never annotated a single move. Nobody noticed.
- **Rule:** grep for ALL consumers of any changed constant
- **Better rule:** express thresholds in terms of `_PAWN_VALUE`, not
  absolute numbers

### "Hand-tuned weights are wrong in surprising ways"
Texel tuning revealed:
- Center control bonus was NEGATIVE (we were rewarding the wrong thing)
- King centralization in endgame was COUNTER-PRODUCTIVE
- Pawn advancement was 3x more important than we thought
- **Implication:** never trust intuition about eval weights. Measure.

### "Contempt doesn't matter as much as you think"
Changing contempt from 0.25 to 0.5 showed no measurable Elo
difference. The search has bigger problems than draw avoidance.

## Architecture traps

### "Fail-hard + fail-soft = silent catastrophe"
The #1 bug of the project. Quiescence used fail-hard returns
(`return alpha` / `return beta`), alphabeta used fail-soft (`return
value`). Combined: quiescence clamped scores to alpha, all root moves
tied at alpha, `random.choice` picked blunders. **29% blunder rate
was considered normal for MONTHS.**
- **Rule:** ALL search functions must use the SAME convention.
  We chose fail-soft throughout.
- **Detection:** trace the window and the actual cutoff value. Compare
  with a full-window probe before blaming an apparent bound.

### "Module-level mutable state = race condition"
`_tt`, `_killers`, `_history` as module globals meant two AIEngine
instances in a Tournament shared state. In practice this caused
test flakiness (puzzle_027) and potential tournament corruption.
- **Fix:** SearchContext per AIEngine instance.
- **Rule:** never store search state in module-level variables.
  Bundle into a context object owned by the caller.

### "Book moves must respect mandatory captures"
Opening book returned a quiet move when captures were mandatory.
The engine played an illegal move. This was a LEGAL CORRECTNESS bug,
not just a strength bug.
- **Rule:** before returning ANY move (book, bitbase, or search),
  verify it's legal in the current position. At minimum:
  `if board.has_any_capture(color)` → move must be a capture.

## Process traps

### "Backward-compat shims are load-bearing"
When we moved `controller.py` from `game/` to `app/`, we left a shim.
The shim is CRITICAL — old code, old settings files, external imports
all depend on it. Never delete a shim without verifying every importer.

### "Tests that always pass are worse than no tests"
Several tests were asserting trivially true things (`assert moves is
not None` on a position where None is impossible). These give false
confidence. Better: assert something SPECIFIC that would FAIL if the
code is wrong.

### "xfail tests are a strength benchmark"
We started with 7 xfailed tactical tests. After Texel tuning, 3 of
them started passing. xfails are NOT "broken tests we ignore" — they
are a quantitative measure of engine improvement. Never delete them;
promote them to passing when the engine grows strong enough.

## QA and regression checks

### Check both directions of state transitions
Preserve the starting player through load, save, export, replay and
analysis. Include a black-first position and undo. For long calls follow
the cancellation signal and deadline into the actual loop and check
for results arriving after close. See `tests/test_audit7_regressions.py`
and `tests/test_game_analyzer_cancel.py`.

### Replay and asynchronous state
- Exercise both PDN entry points with a black-first setup and a finished
  game. Cancel the editor and deliver an old engine result after replacement.
  A computer turn in a replay does not imply a pending search.
- Jump backward, then play a different move and compare the board, replay,
  repetition counts, autosave and exported line. Check the closed capture
  c5:e7:g5:e3:c5 from B:W10,11,18,19:B14 through clicks and both formats.
- For analysis, queue a valid result before Stop, restart, then deliver the
  old result. Check the active job, controls and signal count. Open F3 with
  a populated book to exercise runtime notation formatting.
  See `tests/test_game_recovery.py` and `tests/test_analysis_pane_lifecycle.py`.

### "The QA agent pays for itself — but only with user-level testing"
The QA audit found 12 bugs including 3 CRITICAL in one 2-hour
run. BUT the user then found 6 MORE bugs that QA missed — all in
the "non-default settings" category:
- Playing as Black (not White) → game doesn't start
- Hover dots wrong color when playing Black
- Theme not applied to child dialogs
- Window doesn't shrink after closing dock panel
- Inline styles overriding theme on specific buttons
- Board sizes different across windows

**Root cause:** QA only analyzed CODE, never "played as the user."
Code analysis catches logic bugs; user simulation catches UX bugs.
Both are required. The QA agent's checklist now includes mandatory
"play as user with non-default settings" steps.

### "Non-default settings are where bugs hide"
Developers test the default path. Users click "the other option."
Every setting with N values must be tested with ALL N values, not
just the default. If there's a Side selector with White/Black — test
Black. If there's a Theme with dark/light — test light. If there's
a panel that opens/closes — test the close path.

This is the single highest-ROI testing technique for UI apps.

### "Validation ranges must track schema changes"
GameSave validated `difficulty` in range 1-3, but the difficulty system
was expanded to 1-6. The validation was never updated. Result: every
save/autosave crashed, but autosave's `except Exception: pass` masked
the error. The user's game was never persisted — data loss on close.
- **Rule:** when expanding a value's range, grep for ALL validators.
- **Better rule:** define valid ranges as constants, not inline literals.
- **Detection:** test the save path with the DEFAULT settings, not just
  edge cases. The default difficulty (4) was outside the old range.

### Endgame adjudication and position evaluation
Earlier profiles gave conflicting blanket verdicts for 2K vs 1K.
`Board.check_game_over` keeps playing with that material alone. Test
the position and side to move. White kings a1, c1 against a black king
b2 allow White to win immediately with a1:c3. Check the counters
separately in `tests/test_fmjd_draw_rules.py` and distinguish missing
bitbase records from draws.

### "Never compare notations in different formats"
Game analyzer compared PDN numeric notation ("22-18") with algebraic
("c3-d4"). They never match. The fallback `delta_cp < 5.0` made every
move "best". Use position comparison instead of notation comparison
when the two sides might use different notation systems.

## Session 2026-04-18 — M5/M6 + test audit

### "Multi-jump captures reveal bugs in PDN writers years later"
`king_blunder_bug.pdn` — user's game replay showed AI hanging a king.
Root cause was NOT the AI: `_infer_pdn_move_from_boards` inferred the
mover colour by counting vanished pieces (treating every captured
piece as a source candidate). When captures outnumbered real sources
(3 captures vs 2 pieces moved) the heuristic flipped, storing the
wrong move and misaligning the variation tree. Ply 17 looked like
ply 18 — the king "blundered" because the wrong side was to move.
- **Rule:** consider the destination piece when identifying the mover.
  Check captures returning to the source square and ambiguous paths
  separately. Two board snapshots may lose intermediate landings.
- **Detection:** round-trip test every multi-jump capture through
  write-then-read-then-replay, comparing full capture paths (not just
  source/dest).
- Fixed by `_infer_pdn_move_from_boards` rewrite + 10 regression tests
  in `test_pdn_inference_roundtrip.py`.

### "Retrograde analysis needs all material splits, including lopsided"
3-piece bitbase enumerator only generated balanced splits like 2B+1W
and 1B+2W — never 2B+0W or 0B+2W. But retrograde propagation walks
*backwards* from terminal states; when a capture in a 2B+1W position
leaves 2B+0W, that child state has no entry. Propagation stalled
silently — some positions stayed DRAW because their children were
never visited. Root cause of a non-trivial set of "drawn position
played as win" incidents.
- **Rule:** enumerate EVERY possible material split that the piece
  budget allows, including ones where one side has zero pieces.
- **Detection:** for each (color, remaining_kind) pair, emit the
  single-side-only split and verify it appears in the output keyspace.
- Before relying on a generated base check its provenance, metadata
  and the cases in `test_bitbase_enumeration.py`.

### "Bitbase tie-break must prefer material-preserving wins"
`_bitbase_best_move` iterated candidates and kept the first WIN. Two
winning king moves with different material consequences could receive
the same WLD score. Check the tie-break independently of WLD.
- **Rule:** check the static evaluation among equal WLD outcomes.
  WLD alone gives no distance to conversion.
- Fixed via tuple compare `(score, eval)` + regression guards in
  `test_bitbase_tiebreak.py`.

### "Parametrise to kill test splinter patterns"
Pre-audit: `test_themes.py` had 17 near-identical tests, one per
theme × one per cell-type; `test_ux_polish.py` had 22 tautological
tests against a `_FakeBoardWidget` that never exercised real code.
Audit outcome:
- `test_themes.py`: 17 → 10 via `@pytest.mark.parametrize`
- `test_ux_polish.py`: 22 → 4 against real BoardWidget
- `test_board_editor.py`: `TestEditorModeToggle` 3→1
- Net: -30 tests, same coverage, higher signal density.
- **Rule:** if you see N tests differing only in a single literal,
  parametrise. If a test uses a `_Fake*` that mirrors production
  interface with no logic, it's a tautology — delete and write one
  real test against the production type.

### "Tests that enforce unverified defensive code pay double"
During Phase-A rules-gap audit, `test_kings_only_rule_does_not_fire_with_pawns`
was added expecting the rule to be pawn-aware. It failed — revealing
that production `check_game_over` never checked for pawns. The test
doubled as bug-finder AND regression guard. Budget time for gap-tests
that *assert the behaviour you wish existed*, not just the behaviour
you know exists.

### "pytest markers belong in pyproject.toml, not folk tradition"
Unregistered markers (`@pytest.mark.tactics`, `@pytest.mark.slow`)
produce `PytestUnknownMarkWarning` for every test run and silently
allow typos (`@pytest.mark.slwo` becomes a no-op selector). Register
each marker in `[tool.pytest.ini_options].markers` with a one-line
purpose comment. Now `pytest -m "not slow"` and `pytest -m tactics`
are first-class selectors, documented in one place.

### "Canonical user-data paths prevent path sprawl"
Before: bitbase at `%APPDATA%/DRAUGHTS/bitbase.json`, mined puzzles at
`draughts/resources/mined_puzzles.json` (inside the package!), opening
book at a third location. Three sinks, three migration stories, three
bug surfaces. Consolidated into `draughts/user_data.py` with
`bitbase_dir()` / `books_dir()` / `puzzles_dir()` + a one-shot
`migrate_legacy_paths()`. Any new data artefact goes through this
module — prevents future drift.
