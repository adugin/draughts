---
name: draughts-search-bug-debugging
description: Отладка ошибочных ходов в шашках, alpha-beta, quiescence и таблицы транспозиций на воспроизводимых позициях.
---

# Playbook: Debugging Search Bugs in Minimax Engines

**When to use:** AI makes obviously wrong moves, eval seems incorrect,
search returns unexpected scores, blunder rate is too high.

## Reproduce a search decision

1. Record the position, side to move, prior repetitions and full move
   path. Replay saved games before blaming search. Check whether the move
   came from the book, bitbase, difficulty logic or actual search.
2. Record seed, actual depth, deadline and cancellation. For self-play
   set all limits from AGENTS.md. For example, from the repository root
   with the project environment active and a local reports directory:

```bash
python dev.py play-game --games 1 --depth 5 --max-ply 200 --move-timeout 5 --game-timeout 120 --quiet-limit 40 --heartbeat .planning/reports/hb_debug.log -v
```

3. Isolate search. This example starts at the initial position with no
   history or deadline. Substitute the real position, side and hashes of
   positions already seen twice for a repetition-sensitive case.

```python
from math import inf

from draughts.config import Color
from draughts.game.ai.moves import _apply_move, _generate_all_moves
from draughts.game.ai.search import _alphabeta, _search_best_move
from draughts.game.ai.state import SearchContext
from draughts.game.board import Board

board, color, depth = Board(), Color.WHITE, 3
history = frozenset()
ctx = SearchContext()
move = _search_best_move(board, color, max_depth=depth, ctx=ctx,
                         game_position_hashes=history)
print(move, ctx.last_score)
for kind, path in _generate_all_moves(board, color):
    child = _apply_move(board, kind, path)
    score = _alphabeta(child, depth - 1, -inf, inf, False,
                       color.opponent, color, SearchContext(), path_hashes=history)
    sep = ":" if kind == "capture" else "-"
    print(sep.join(Board.pos_to_notation(x, y) for x, y in path), score)
```

4. Compare the chosen move and full-window scores at each completed
   depth. Root siblings searched with a raised alpha may return bounds.
   Check the first divergence, including move ordering, reductions,
   path hashes and the sign of evaluation. A change with depth or an
   exact match to alpha alone does not prove a bug.
5. Vary one factor at a time. Sweep alpha for one child with a fresh
   context per probe. Trace cutoffs in both alphabeta and quiescence.
   Compare fresh and reused TT entries, logging key, depth, flag, window
   and root color. Clearing the module default context does not reset
   the separate contexts owned by AIEngine instances.
6. Turn the smallest confirmed failure into a regression test. Follow
   AGENTS.md before any changes to the AI package.

## Previous bugs found with this technique

1. **Quiescence fail-hard** (BUG of the project): `return alpha`
   instead of `return stand_pat`. All root moves tied at alpha.
   random.choice picked blunders. 29% blunder rate was "normal".
2. **Off-diagonal penalty regression**: seed bench showed -19 eval
   drop. Traced to king_distance_score returning 0 for most targets.
3. **Depth boost timeout**: L6 (depth 8+2=10) hitting move_timeout.
   Traced via perf_baseline showing endgame 4x slower.
