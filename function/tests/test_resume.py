"""
Tests for manual trial resume (function/io/resume_state.py, path_builder run dirs).

Real participant folders are copied to a temp dir before use and hashed
before/after the whole run, so existing data is never modified.

Usage:
    python -m unittest function.tests.test_resume -v
"""

import csv
import hashlib
import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from psychopy import core

from function.config import settings as cfg
from function.io.event_logger import log_event
from function.io.path_builder import create_next_run_dir, list_run_dirs
from function.io.resume_state import (
    STIMULUS_ORDER_FILENAME, ResumeError, classify_prior_exposure, is_anchor_due,
    load_completed_trials, plan_resume, save_stimulus_order,
)
from function.io.session_saver import save_session_info
from function.io.trial_saver import append_trial_row
from function.phases.data_loader import get_stimulus_id, load_video_paths
from utils.neon_client import NullNeonClient, session_end_event, session_start_event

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


class TestNeonMarkers(unittest.TestCase):
    def test_normal_session_names_unchanged(self):
        self.assertEqual(session_start_event("1204", "1"), "SESSION_START_1204_1")
        self.assertEqual(session_end_event(), "SESSION_END")

    def test_resumed_run_names(self):
        self.assertEqual(session_start_event("1204", "1", "run-2"), "SESSION_START_1204_1_run-2")
        self.assertEqual(session_start_event("1204", "1", "run-3"), "SESSION_START_1204_1_run-3")
        self.assertEqual(session_end_event("run-2"), "SESSION_END_run-2")


def write_event_log(d: Path, rows):
    with open(d / "event_log.csv", "w", newline="", encoding="utf-8") as f:
        f.write("trial_id,event,global_time,flip_time\n")
        for trial, ev in rows:
            f.write(f"{trial},{ev},0.0,\n")


class TestPriorExposure(TempSessionMixin, unittest.TestCase):
    def exposure(self, d, trials):
        return {t: s for t, (s, _) in
                classify_prior_exposure(d, trials, load_completed_trials(d)).items()}

    # Real logs (copied): each interruption point is a different exposure case.
    def test_sub1204_trial31_none(self):
        """Stopped after trial 30's response; trial 31 never started."""
        plan = plan_resume(self.copy_real("1204"), self.ids,
                           start_trial=31, task_mode="time_boundary")
        self.assertEqual(plan["prior_exposure"], {"31": "none"})

    def test_sub006_trial28_partial(self):
        """Quit during a pause in trial 28's video (VIDEO_ONSET, no OFFSET)."""
        self.assertEqual(self.exposure(self.copy_real("006"), [28]), {28: "partial"})

    def test_sub002_trial5_full(self):
        """Quit at trial 5's response screen, after VIDEO_OFFSET."""
        self.assertEqual(self.exposure(self.copy_real("002"), [5]), {5: "full"})

    def test_gap_trials_classified(self):
        plan = plan_resume(self.copy_real("1204"), self.ids, start_trial=33,
                           task_mode="time_boundary", confirm_gap=True)
        self.assertEqual(plan["prior_exposure"], {"31": "none", "32": "none", "33": "none"})

    # Missing / incomplete logs must never become "none".
    def test_missing_event_log_unknown(self):
        d = self.make_new_style_session(n_completed=5)
        plan = plan_resume(d, self.ids, start_trial=6, task_mode="time_boundary")
        self.assertEqual(plan["prior_exposure"], {"6": "unknown"})
        self.assertIn("event_log.csv", plan["prior_exposure_evidence"]["6"])

    def test_corrupt_event_log_unknown(self):
        d = self.make_new_style_session(n_completed=5)
        (d / "event_log.csv").write_text("garbage\x00\n1,2\n")
        self.assertEqual(self.exposure(d, [6]), {6: "unknown"})

    def test_bad_trial_id_unknown(self):
        d = self.make_new_style_session(n_completed=5)
        write_event_log(d, [(5, "VIDEO_OFFSET"), ("x", "VIDEO_ONSET")])
        self.assertEqual(self.exposure(d, [6]), {6: "unknown"})

    def test_root_log_ok_run2_crashed_unknown(self):
        d = self.make_new_style_session(n_completed=5)
        write_event_log(d, [(5, "VIDEO_ONSET"), (5, "VIDEO_OFFSET")])
        run2 = create_next_run_dir(d)
        save_session_info(run2, start_trial=6)  # run-2 started, then hard crash: no event log
        self.assertEqual(self.exposure(d, [6]), {6: "unknown"})

    def test_positive_evidence_wins_over_missing_log(self):
        d = self.make_new_style_session(n_completed=5)
        write_event_log(d, [(6, "VIDEO_ONSET")])
        run2 = create_next_run_dir(d)
        save_session_info(run2, start_trial=6)
        self.assertEqual(self.exposure(d, [6]), {6: "partial"})

    def test_run_without_session_info_ignored(self):
        """run-N created but crashed before session_info.json: nothing was shown."""
        d = self.make_new_style_session(n_completed=5)
        write_event_log(d, [(5, "VIDEO_OFFSET")])
        create_next_run_dir(d)
        self.assertEqual(self.exposure(d, [6]), {6: "none"})

    def test_crashed_run_starting_later_does_not_affect_earlier_trial(self):
        d = self.make_new_style_session(n_completed=5)
        write_event_log(d, [(5, "VIDEO_OFFSET")])
        run2 = create_next_run_dir(d)
        save_session_info(run2, start_trial=8)
        self.assertEqual(self.exposure(d, [6, 8]), {6: "none", 8: "unknown"})

    def test_frame_log_counts_as_full(self):
        d = self.make_new_style_session(n_completed=5)
        (d / "trial_6").mkdir()
        (d / "trial_6" / "frame_log.csv").write_text("frame_idx\n")
        self.assertEqual(self.exposure(d, [6]), {6: "full"})


# ─── End-to-end main() with display/hardware mocked ──────────────────────────

class FakeNeon(NullNeonClient):
    instances = []

    def __init__(self, subject_id="", session_id="", run_label=None, **kw):
        super().__init__()
        self.subject_id, self.session_id, self.run_label = subject_id, session_id, run_label
        self.markers = []
        FakeNeon.instances.append(self)

    def start_session(self):
        self.markers.append(session_start_event(self.subject_id, self.session_id, self.run_label))

    def close(self, flush_timeout_s=5.0):
        self.markers.append(session_end_event(self.run_label))
        return True


class TestMainResume(TempSessionMixin, unittest.TestCase):
    """Runs main.main() for real file I/O; window, keyboard, LabJack and trial
    presentation are mocked. fake_run_trial logs VIDEO_ONSET/OFFSET like play_video."""

    def setUp(self):
        super().setUp()
        import main as main_mod
        self.main_mod = main_mod
        self.trial_calls, self.anchor_calls, self.instruction_texts = [], [], []
        self.abort_at = None
        FakeNeon.instances = []

    def fake_run_trial(self, *, trial_i, event_log, exp_clock, session_dir, **kw):
        self.trial_calls.append((trial_i, session_dir))
        log_event(event_log, trial_i, "VIDEO_ONSET", exp_clock)
        if trial_i == self.abort_at:
            raise SystemExit("escape")  # what core.quit() does mid-video
        log_event(event_log, trial_i, "VIDEO_OFFSET", exp_clock)
        return "short", 1.0, []

    def run_main(self, subject, **kwargs):
        session_dir = self.tmp / f"sub-{subject}" / "ses-1"
        m = self.main_mod
        fake_core = mock.MagicMock(Clock=core.Clock)
        patches = [
            mock.patch.object(m, "get_subject_info",
                              return_value={"subject_id": subject, "session": "1"}),
            mock.patch.object(m, "build_session_dir", return_value=session_dir),
            mock.patch.object(m, "get_session_dir",
                              side_effect=lambda *a: session_dir.mkdir(parents=True,
                                                                       exist_ok=True) or session_dir),
            mock.patch.object(m, "create_window"),
            mock.patch.object(m, "create_neon_apriltags"),
            mock.patch.object(m, "init_marker"),
            mock.patch.object(m, "kb_module"),
            mock.patch.object(m, "init_labjack"),
            mock.patch.object(m, "close_labjack"),
            mock.patch.object(m, "send_trigger"),
            mock.patch.object(m, "save_timing_diagnostics"),
            mock.patch.object(m, "save_neon_event_log"),
            mock.patch.object(m, "core", fake_core),
            mock.patch.object(m, "run_instruction",
                              side_effect=lambda win, kb, text: self.instruction_texts.append(text)),
            mock.patch.object(m, "run_anchor",
                              side_effect=lambda *a, **k: self.anchor_calls.append(k["trial_i"])),
            mock.patch.object(m, "run_trial", side_effect=self.fake_run_trial),
            mock.patch.object(m, "run_break"),
            mock.patch.object(m, "run_ending"),
            mock.patch.object(m, "NeonEventClient", FakeNeon),
            mock.patch.object(cfg, "USE_NEON", True),
            # original task; recall-enabled runs are covered in test_recall.py
            mock.patch.object(cfg, "RECALL_ENABLED", False),
        ]
        for p in patches:
            p.start()
        try:
            m.main(**kwargs)
        finally:
            for p in reversed(patches):
                p.stop()
        return session_dir

    def read_csv(self, path):
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def test_new_session_unchanged_behaviour(self):
        d = self.run_main("new", task_mode="time_boundary")
        self.assertEqual([t for t, _ in self.trial_calls], list(range(1, len(self.ids) + 1)))
        self.assertTrue(all(sd == d for _, sd in self.trial_calls))
        self.assertEqual(self.anchor_calls, [1])
        self.assertIn(cfg.ANCHOR_INSTRCTION, self.instruction_texts)
        self.assertEqual(FakeNeon.instances[0].markers, ["SESSION_START_new_1", "SESSION_END"])
        self.assertEqual(list_run_dirs(d), [])

    def test_resume_twice_sub1204(self):
        d = self.copy_real("1204")
        root_before = hash_tree(d)

        # run-2: starts at 31, Escape during trial 33's video
        self.abort_at = 33
        with self.assertRaises(SystemExit):
            self.run_main("1204", task_mode="time_boundary", resume=True, start_trial=31)
        run2 = d / "run-2"
        self.assertEqual([t for t, _ in self.trial_calls], [31, 32, 33])
        self.assertTrue(all(sd == run2 for _, sd in self.trial_calls))
        self.assertEqual(self.anchor_calls, [])
        self.assertNotIn(cfg.ANCHOR_INSTRCTION, self.instruction_texts)
        self.assertEqual(FakeNeon.instances[-1].markers,
                         ["SESSION_START_1204_1_run-2", "SESSION_END_run-2"])
        self.assertEqual([r["trial"] for r in self.read_csv(run2 / "trials.csv")], ["31", "32"])
        self.assertEqual(sorted({r["trial_id"] for r in self.read_csv(run2 / "event_log.csv")}),
                         ["31", "32", "33"])
        info2 = json.loads((run2 / "session_info.json").read_text(encoding="utf-8"))
        self.assertEqual((info2["run"], info2["start_trial"]), (2, 31))
        self.assertEqual(info2["prior_exposure"], {"31": "none"})

        # run-3: resume at 33; its video was partially shown in run-2
        self.trial_calls, self.instruction_texts, self.abort_at = [], [], None
        self.run_main("1204", task_mode="time_boundary", resume=True, start_trial=33)
        run3 = d / "run-3"
        self.assertEqual([t for t, _ in self.trial_calls], list(range(33, len(self.ids) + 1)))
        self.assertEqual(self.anchor_calls, [])  # incl. later grid positions (37, 43, ...)
        self.assertNotIn(cfg.ANCHOR_INSTRCTION, self.instruction_texts)
        self.assertEqual(FakeNeon.instances[-1].markers,
                         ["SESSION_START_1204_1_run-3", "SESSION_END_run-3"])
        info3 = json.loads((run3 / "session_info.json").read_text(encoding="utf-8"))
        self.assertEqual(info3["run"], 3)
        self.assertEqual(info3["prior_exposure"], {"33": "partial"})
        self.assertEqual(self.read_csv(run3 / "trials.csv")[0]["trial"], "33")

        # earlier runs untouched
        self.assertEqual({k: v for k, v in hash_tree(d).items()
                          if not k.startswith(("run-2", "run-3"))}, root_before)
        self.assertEqual([r["trial"] for r in self.read_csv(run2 / "trials.csv")], ["31", "32"])

        # all trials now complete exactly once across runs
        completed = load_completed_trials(d)
        self.assertEqual(sorted(completed), list(range(1, len(self.ids) + 1)))


if __name__ == "__main__":
    unittest.main()
