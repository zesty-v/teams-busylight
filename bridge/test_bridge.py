"""Unit tests for the pure helpers in teams_light_bridge.py.

Run with:  python3 -m unittest test_bridge -v   (works in WSL too)
"""

import os
import tempfile
import time
import unittest
from pathlib import Path

import mic_sessions
import teams_light_bridge as bridge


# Real line shapes captured from new Teams logs.
ACTION = ("2026-08-10T06:53:35.976887+02:00 0x000040e0 <INFO> "
          "native_modules::UserDataCrossCloudModule: Received Action: "
          "UserPresenceAction: {{cloud_context: {cloud}, "
          "availability: {status}}}\n")
OVERLAY = ("2026-08-07T19:05:12.263235+02:00 0x00008ea8 <INFO> "
           "TaskbarService: SetTaskbarIconOverlay overlay description:"
           "No items, status {status}\n")


class ParsePresenceTest(unittest.TestCase):
    def test_user_presence_action(self):
        self.assertEqual(
            bridge.parse_presence(ACTION.format(
                cloud="https://teams.microsoft.com", status="Busy")),
            ("https://teams.microsoft.com", "Busy"))
        self.assertEqual(
            bridge.parse_presence(ACTION.format(
                cloud="https://teams.live.com", status="Available")),
            ("https://teams.live.com", "Available"))

    def test_legacy_overlay(self):
        self.assertEqual(
            bridge.parse_presence(OVERLAY.format(status="Available")),
            ("taskbar-overlay", "Available"))
        self.assertEqual(
            bridge.parse_presence(OVERLAY.format(status="Do not disturb")),
            ("taskbar-overlay", "Do not disturb"))

    def test_non_presence_lines(self):
        self.assertIsNone(bridge.parse_presence(
            "TaskbarBadgeServicePackaged: Setting badge NoBadge"))
        self.assertIsNone(bridge.parse_presence(
            "SetTaskbarIconOverlay overlay description:"
            "Requires your attention"))
        self.assertIsNone(bridge.parse_presence(""))

    def test_busy_classification(self):
        # Red: explicit DND and unambiguous in-a-call statuses.
        for status in ("DoNotDisturb", "Do not disturb", "do not disturb",
                       "DoNotDisturbIdle", "InACall", "In a call",
                       "OnThePhone", "Presenting", "InAConferenceCall"):
            self.assertTrue(bridge.is_busy_status(status), status)
        # Not red: calendar-driven statuses (Busy, In a meeting) stay
        # green — a calendar block outliving the actual meeting must not
        # keep the light on. Real calls are caught by the mic watcher.
        for status in ("Busy", "BusyIdle", "InAMeeting", "In a meeting",
                       "Available", "Away", "BeRightBack",
                       "Be right back", "Appear offline", "Offline",
                       "PresenceUnknown", "Unknown", ""):
            self.assertFalse(bridge.is_busy_status(status), status)

    def test_any_busy(self):
        self.assertFalse(bridge.any_busy({}))
        self.assertFalse(bridge.any_busy(
            {"https://teams.microsoft.com": "Available"}))
        self.assertFalse(bridge.any_busy(
            {"https://teams.microsoft.com": "Busy",
             "https://teams.live.com": "Available"}))
        self.assertTrue(bridge.any_busy(
            {"https://teams.microsoft.com": "DoNotDisturb",
             "https://teams.live.com": "Available"}))


class LogFileTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name: str, *lines: str, age: float = 0) -> Path:
        path = self.dir / name
        path.write_text("noise line\n" + "".join(lines) + "more noise\n")
        if age:
            t = time.time() - age
            os.utime(path, (t, t))
        return path

    def test_newest_log(self):
        self._write("MSTeams_old.log", age=100)
        new = self._write("MSTeams_new.log")
        self.assertEqual(bridge.newest_log(self.dir), new)

    def test_newest_log_empty_dir(self):
        self.assertIsNone(bridge.newest_log(self.dir))
        self.assertIsNone(bridge.newest_log(self.dir / "does-not-exist"))

    def test_initial_clouds_tracks_per_cloud(self):
        # Work went DND, then personal went Available afterwards: the
        # work DND must survive (any_busy stays True).
        self._write(
            "MSTeams_a.log",
            ACTION.format(cloud="https://teams.microsoft.com",
                          status="DoNotDisturb"),
            ACTION.format(cloud="https://teams.live.com",
                          status="Available"))
        clouds = bridge.initial_clouds(self.dir)
        self.assertEqual(clouds,
                         {"https://teams.microsoft.com": "DoNotDisturb",
                          "https://teams.live.com": "Available"})
        self.assertTrue(bridge.any_busy(clouds))

    def test_initial_clouds_later_line_wins_per_cloud(self):
        self._write(
            "MSTeams_a.log",
            ACTION.format(cloud="https://teams.microsoft.com",
                          status="Busy"),
            ACTION.format(cloud="https://teams.microsoft.com",
                          status="Available"))
        self.assertEqual(
            bridge.initial_clouds(self.dir),
            {"https://teams.microsoft.com": "Available"})

    def test_initial_clouds_spans_files_oldest_first(self):
        # Older file has work=Busy; newer file only mentions personal.
        # Both must be present; newer file must not erase older state.
        self._write("MSTeams_old.log",
                    ACTION.format(cloud="https://teams.microsoft.com",
                                  status="Busy"),
                    age=100)
        self._write("MSTeams_new.log",
                    ACTION.format(cloud="https://teams.live.com",
                                  status="Away"))
        self.assertEqual(
            bridge.initial_clouds(self.dir),
            {"https://teams.microsoft.com": "Busy",
             "https://teams.live.com": "Away"})

    def test_initial_clouds_empty(self):
        self.assertEqual(bridge.initial_clouds(self.dir), {})


class MicAppsTest(unittest.TestCase):
    """Mapping processes with an active capture stream to monitored apps."""

    TEAMS = "MSTeams_8wekyb3d8bbwe"
    WHATSAPP = "5319275A.WhatsAppDesktop_cv1g1gvanyjgm"

    def apps(self, pids, parents, families):
        return mic_sessions.match_apps(
            pids, parents, families.get, bridge.MIC_APPS)

    def test_app_process_itself(self):
        self.assertEqual(self.apps([10], {10: 1}, {10: self.TEAMS}),
                         ["Teams"])

    def test_child_process_without_package_identity(self):
        # WebView2 helpers capture audio on behalf of the packaged app.
        self.assertEqual(
            self.apps([30], {30: 20, 20: 10, 10: 1}, {10: self.WHATSAPP}),
            ["WhatsApp"])

    def test_unmonitored_and_system_sessions_ignored(self):
        self.assertEqual(
            self.apps([0, 40], {40: 1}, {40: "Other_abc"}), [])
        self.assertEqual(self.apps([], {}, {}), [])

    def test_several_sessions_reported_once(self):
        self.assertEqual(
            self.apps([11, 10, 50], {11: 10, 10: 1, 50: 1},
                      {10: self.TEAMS, 50: self.WHATSAPP}),
            ["Teams", "WhatsApp"])

    def test_parent_cycle_terminates(self):
        # Windows reuses PIDs, so recorded parents can form a loop.
        self.assertEqual(self.apps([1], {1: 2, 2: 1}, {}), [])


class MicWatcherTest(unittest.TestCase):
    def test_detection_failure_means_not_busy(self):
        def broken(_apps):
            raise OSError("audio service down")
        with self.assertLogs("bridge", "WARNING"):
            self.assertEqual(bridge.mic_in_use_apps(broken), [])


if __name__ == "__main__":
    unittest.main()
