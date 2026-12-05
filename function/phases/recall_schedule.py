"""
recall_schedule.py
------------------
Where the recall sessions fall in the trial sequence. Pure functions (no
PsychoPy), shared by main.py, run_recall.py and resume_state.py.

Blocks are the trial ranges between breaks (settings.BREAK_INTERVAL). Each
block is closed by one recall, which runs right after the block's last
trial is saved and before the break:

    60 trials, interval 10 -> recalls after trials 10, 20, 30, 40, 50, 60
                              (6 recalls, 5 breaks; recall 6 precedes the ending)

When n_trials is not a multiple of the interval, the final partial block
also gets a recall (e.g. 62 trials -> a 7th recall after trial 62 covering
trials 61-62), so every video is followed by a recall.
"""

from typing import List, NamedTuple, Optional


class RecallBlock(NamedTuple):
    recall_id: int
    first_trial: int
    last_trial: int

    @property
    def trials(self) -> List[int]:
        return list(range(self.first_trial, self.last_trial + 1))


def recall_blocks(n_trials: int, interval: int) -> List[RecallBlock]:
    if interval < 1:
        raise ValueError(f"BREAK_INTERVAL must be >= 1, got {interval}")
    return [
        RecallBlock(i + 1, first, min(first + interval - 1, n_trials))
        for i, first in enumerate(range(1, n_trials + 1, interval))
    ]


def block_for_trial(trial: int, n_trials: int, interval: int) -> RecallBlock:
    return recall_blocks(n_trials, interval)[(trial - 1) // interval]


def recall_due_after(trial: int, n_trials: int, interval: int) -> Optional[RecallBlock]:
    """The block whose recall follows *trial*, or None."""
    block = block_for_trial(trial, n_trials, interval)
    return block if trial == block.last_trial else None


def is_break_due(trial: int, n_trials: int, interval: int) -> bool:
    """Original break rule from main.py: every `interval` trials, never after the last."""
    return trial < n_trials and trial % interval == 0
