"""
Tests for manual trial resume (function/io/resume_state.py, path_builder run dirs).

Real participant folders are copied to a temp dir before use and hashed
before/after the whole run, so existing data is never modified.

Usage:
    python -m unittest function.tests.test_resume -v
"""

import csv
import hashlib
import random
import shutil
import tempfile
import unittest
from pathlib import Path

from function.config import settings as cfg
from function.io.path_builder import create_next_run_dir, list_run_dirs
from function.io.resume_state import (
    STIMULUS_ORDER_FILENAME, ResumeError, is_anchor_due, plan_resume, save_stimulus_order,
)
from function.io.session_saver import save_session_info
from function.io.trial_saver import append_trial_row
from function.phases.data_loader import get_stimulus_id, load_video_paths

REAL_SUBJECTS = ["1204", "1116", "006", "002"]


def current_stimulus_ids():
    """Same ordering as main.py."""
    paths = load_video_paths()
    random.Random(cfg.VIDEO_ORDER_SEED).shuffle(paths)
    return [get_stimulus_id(p) for p in paths]


def hash_tree(root: Path) -> dict:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def setUpModule():
    global BEFORE_HASHES
    BEFORE_HASHES = {s: hash_tree(cfg.DATA_DIR / f"sub-{s}") for s in REAL_SUBJECTS}


def tearDownModule():
    for s in REAL_SUBJECTS:
        after = hash_tree(cfg.DATA_DIR / f"sub-{s}")
        assert after == BEFORE_HASHES[s], f"sub-{s} was modified by the tests!"
    print("\n[test_resume] real participant data unchanged:",
          ", ".join(f"sub-{s}" for s in REAL_SUBJECTS))


class TempSessionMixin:
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="resume_test_"))
        self.ids = current_stimulus_ids()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def copy_real(self, subject):
        dst = self.tmp / f"sub-{subject}" / "ses-1"
        shutil.copytree(cfg.DATA_DIR / f"sub-{subject}" / "ses-1", dst)
        return dst

    def make_new_style_session(self, n_completed=0, anchor_done=True, order_file=True):
        """Session as written by the current code (stimulus_order.csv at the root)."""
        d = self.tmp / "sub-new" / "ses-1"
        d.mkdir(parents=True)
        save_session_info(d, n_trials=len(self.ids), task_mode="time_boundary")
        if order_file:
            save_stimulus_order(self.ids, d)
        if anchor_done:
            (d / "anchor_1").mkdir()
            (d / "anchor_1" / "frame_log.csv").write_text("frame_idx\n")
        for t in range(1, n_completed + 1):
            append_trial_row(self.row(t), d)
        return d

    def row(self, trial, mode="time_boundary"):
        sid = self.ids[trial - 1]
        typ, theme, stem = sid.split("/")
        return {"trial": trial, "video": stem + ".mp4", "type": typ, "theme": theme,
                "response": "short", "rt": 1.0, "stimulus_id": sid, "task_mode": mode}


class TestRealParticipants(TempSessionMixin, unittest.TestCase):
    def test_sub1204_resume_from_31(self):
        plan = plan_resume(self.copy_real("1204"), self.ids,
                           start_trial=31, task_mode="time_boundary")
        self.assertEqual(plan["last_completed_trial"], 30)
        self.assertEqual(plan["n_completed_trials"], 30)
        self.assertEqual(plan["skipped_trials"], [])
        self.assertEqual(plan["stimulus_order_validation"], "partial")
        self.assertTrue(plan["anchor_completed_before_resume"])
        self.assertFalse(plan["run_anchor"])

    def test_sub1204_wrong_mode_blocked(self):
        with self.assertRaisesRegex(ResumeError, "Task mode mismatch"):
            plan_resume(self.copy_real("1204"), self.ids, start_trial=31, task_mode="time_only")

    def test_sub1116_resume_from_31_time_only(self):
        plan = plan_resume(self.copy_real("1116"), self.ids,
                           start_trial=31, task_mode="time_only")
        self.assertEqual(plan["last_completed_trial"], 30)
        self.assertEqual(plan["original_task_mode_source"], "inferred_legacy")
        self.assertEqual(plan["stimulus_order_validation"], "partial")
        self.assertFalse(plan["run_anchor"])

    def test_sub1116_time_boundary_blocked(self):
        with self.assertRaisesRegex(ResumeError, "Task mode mismatch"):
            plan_resume(self.copy_real("1116"), self.ids,
                        start_trial=31, task_mode="time_boundary")

    def test_sub006_blocked(self):
        with self.assertRaisesRegex(ResumeError, "Stimulus set mismatch"):
            plan_resume(self.copy_real("006"), self.ids, start_trial=28, task_mode="time_only")

    def test_sub002_blocked(self):
        with self.assertRaisesRegex(ResumeError, "Stimulus set mismatch"):
            plan_resume(self.copy_real("002"), self.ids, start_trial=5, task_mode="time_only")

    def test_repeat_completed_trial_blocked(self):
        with self.assertRaisesRegex(ResumeError, "already completed"):
            plan_resume(self.copy_real("1204"), self.ids,
                        start_trial=30, task_mode="time_boundary")

    def test_gap_requires_confirmation(self):
        d = self.copy_real("1204")
        with self.assertRaisesRegex(ResumeError, "--confirm-gap"):
            plan_resume(d, self.ids, start_trial=33, task_mode="time_boundary")
        plan = plan_resume(d, self.ids, start_trial=33, task_mode="time_boundary",
                           confirm_gap=True)
        self.assertEqual(plan["skipped_trials"], [31, 32])

    def test_out_of_range_blocked(self):
        with self.assertRaisesRegex(ResumeError, "between 1 and"):
            plan_resume(self.copy_real("1204"), self.ids,
                        start_trial=len(self.ids) + 1, task_mode="time_boundary")

    def test_plan_is_read_only(self):
        d = self.copy_real("1204")
        before = hash_tree(d)
        plan_resume(d, self.ids, start_trial=31, task_mode="time_boundary")
        self.assertEqual(hash_tree(d), before)
        self.assertEqual(list_run_dirs(d), [])

    def test_second_resume_sees_run2(self):
        """Simulate run-2 finishing trials 31-32, then resume again."""
        d = self.copy_real("1204")
        plan_resume(d, self.ids, start_trial=31, task_mode="time_boundary")
        run2 = create_next_run_dir(d)
        self.assertEqual(run2.name, "run-2")
        save_stimulus_order(self.ids, run2)
        for t in (31, 32):
            append_trial_row(self.row(t), run2)

        with self.assertRaisesRegex(ResumeError, "already completed"):
            plan_resume(d, self.ids, start_trial=31, task_mode="time_boundary")
        plan = plan_resume(d, self.ids, start_trial=33, task_mode="time_boundary")
        self.assertEqual(plan["last_completed_trial"], 32)
        # run-2's order file does not prove the original order of a legacy session
        self.assertEqual(plan["stimulus_order_validation"], "partial")
        self.assertEqual(create_next_run_dir(d).name, "run-3")


class TestRunDirs(TempSessionMixin, unittest.TestCase):
    def test_first_run_is_run2(self):
        self.assertEqual(create_next_run_dir(self.tmp).name, "run-2")

    def test_highest_plus_one_with_gaps(self):
        (self.tmp / "run-2").mkdir()
        (self.tmp / "run-5").mkdir()
        (self.tmp / "run-x").mkdir()  # ignored
        new = create_next_run_dir(self.tmp)
        self.assertEqual(new.name, "run-6")
        self.assertEqual([n for n, _ in list_run_dirs(self.tmp)], [2, 5, 6])

    def test_never_reuses_existing(self):
        a = create_next_run_dir(self.tmp)
        (a / "trials.csv").write_text("keep\n")
        b = create_next_run_dir(self.tmp)
        self.assertNotEqual(a, b)
        self.assertEqual((a / "trials.csv").read_text(), "keep\n")


class TestResumeFromTrial1(TempSessionMixin, unittest.TestCase):
    def test_anchor_done_no_trials(self):
        plan = plan_resume(self.make_new_style_session(n_completed=0, anchor_done=True),
                           self.ids, start_trial=1, task_mode="time_boundary")
        self.assertEqual(plan["last_completed_trial"], 0)
        self.assertTrue(plan["anchor_completed_before_resume"])
        self.assertFalse(plan["run_anchor"])

    def test_anchor_not_done(self):
        plan = plan_resume(self.make_new_style_session(n_completed=0, anchor_done=False),
                           self.ids, start_trial=1, task_mode="time_boundary")
        self.assertFalse(plan["anchor_completed_before_resume"])
        self.assertTrue(plan["run_anchor"])

    def test_anchor_offset_in_event_log_counts(self):
        d = self.make_new_style_session(n_completed=0, anchor_done=False)
        (d / "event_log.csv").write_text("trial_id,event\n1,ANCHOR_OFFSET\n")
        plan = plan_resume(d, self.ids, start_trial=1, task_mode="time_boundary")
        self.assertFalse(plan["run_anchor"])

    def test_resume_anchor_true_reruns(self):
        plan = plan_resume(self.make_new_style_session(n_completed=5), self.ids,
                           start_trial=6, task_mode="time_boundary", resume_anchor=True)
        self.assertTrue(plan["run_anchor"])

    def test_missing_session_blocked(self):
        with self.assertRaisesRegex(ResumeError, "does not exist"):
            plan_resume(self.tmp / "nope", self.ids, start_trial=1, task_mode="time_only")


class TestStimulusOrder(TempSessionMixin, unittest.TestCase):
    def test_complete_validation(self):
        plan = plan_resume(self.make_new_style_session(n_completed=10), self.ids,
                           start_trial=11, task_mode="time_boundary")
        self.assertEqual(plan["stimulus_order_validation"], "complete")

    def test_altered_order_file_blocked(self):
        d = self.make_new_style_session(n_completed=10)
        swapped = list(self.ids)
        swapped[40], swapped[41] = swapped[41], swapped[40]  # differs only in unplayed trials
        save_stimulus_order(swapped, d)
        with self.assertRaisesRegex(ResumeError, "Saved stimulus order differs"):
            plan_resume(d, self.ids, start_trial=11, task_mode="time_boundary")

    def test_completed_row_mismatch_blocked(self):
        d = self.make_new_style_session(n_completed=0)
        row = self.row(1)
        row["stimulus_id"] = self.ids[1]
        append_trial_row(row, d)
        with self.assertRaisesRegex(ResumeError, "Stimulus order mismatch"):
            plan_resume(d, self.ids, start_trial=2, task_mode="time_boundary")

    def test_order_file_roundtrip(self):
        d = self.tmp
        save_stimulus_order(self.ids, d)
        with open(d / STIMULUS_ORDER_FILENAME, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), len(self.ids))
        self.assertEqual(rows[0]["trial"], "1")
        self.assertEqual(rows[0]["stimulus_id"], self.ids[0])


class TestAnchorSchedule(unittest.TestCase):
    N, INTERVAL, MAX = 62, 6, 1

    def presented(self, *, anchor_enabled, is_resume, first_trial):
        count, shown = 0, []
        for t in range(first_trial, self.N + 1):
            if is_anchor_due(t, anchor_enabled=anchor_enabled, anchor_count=count,
                             max_anchors=self.MAX, interval=self.INTERVAL,
                             is_resume=is_resume, first_trial=first_trial):
                count += 1
                shown.append(t)
        return shown

    def test_new_session_unchanged(self):
        self.assertEqual(self.presented(anchor_enabled=True, is_resume=False, first_trial=1), [1])

    def test_resume_anchor_done_never_presents(self):
        for first in (1, 7, 31, 61):  # 1, 7, 61 are on the original schedule grid
            self.assertEqual(
                self.presented(anchor_enabled=False, is_resume=True, first_trial=first), [])

    def test_resume_with_anchor_presents_once_at_start(self):
        self.assertEqual(self.presented(anchor_enabled=True, is_resume=True, first_trial=31), [31])

    def test_setting_default(self):
        self.assertIs(cfg.RESUME_ANCHOR, False)


if __name__ == "__main__":
    unittest.main()
