#!/usr/bin/env python3
# Unit tests for the alarm logic (standard library only):  python3 -m unittest discover -s tests
import io
import os
import sys
import tempfile
import threading
import time
import unittest
import wave
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import anchorscreen as A  # noqa: E402

ANCHOR = {"latitude": 40.9236, "longitude": 9.5172}


def north(m):
    return {"latitude": ANCHOR["latitude"] + m / 111195.0, "longitude": ANCHOR["longitude"]}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        A.CFG["state_file"] = os.path.join(self.tmp, "state.json")
        A.CFG["silence_rearm_m"] = 15.0
        A.CFG["silence_fault_s"] = 900.0
        A.CFG["out_confirm_s"] = 30.0
        self.a = A.Anchor()
        self.a.on_connect(auth=None, plugin=True)

    def anchored(self, radius=30.0, boat_m=10.0, warn=None):
        a = self.a
        a.on_value("navigation.anchor.position", ANCHOR)
        a.on_value("navigation.anchor.maxRadius", radius)
        if warn:
            a.on_value("navigation.anchor.warningRadius", warn)
        self.boat(boat_m)
        return a

    def boat(self, m):
        self.a.on_value("navigation.position", north(m))
        self.a.on_value("navigation.anchor.currentRadius", m)

    def notif(self, state, method=("visual", "sound"), msg="Anchor Alarm - X"):
        self.a.on_value("notifications.navigation.anchor",
                        {"state": state, "method": list(method), "message": msg})

    def run_tick(self, now=None):
        """Like tick(): evaluate and remember the causes (silence() works on them)."""
        with self.a.lock:
            self.a.causes = self.a.evaluate(now)
            return [(c["id"], c["silenced"]) for c in self.a.causes]

    def causes(self, now=None):
        with self.a.lock:
            return self.a.evaluate(now)


class TestGeo(unittest.TestCase):
    def test_distance_one_degree_latitude(self):
        self.assertAlmostEqual(A.distance_m(0, 0, 1, 0), 111195, delta=5)

    def test_bearing(self):
        self.assertAlmostEqual(A.bearing_deg(0, 0, 1, 0), 0, delta=0.01)
        self.assertAlmostEqual(A.bearing_deg(0, 0, 0, 1), 90, delta=0.01)

    def test_latlon_rejects_garbage(self):
        self.assertIsNone(A.latlon(None))
        self.assertIsNone(A.latlon({"latitude": "x", "longitude": 1}))
        self.assertIsNone(A.latlon({"latitude": 91, "longitude": 1}))
        self.assertIsNone(A.latlon({"latitude": float("nan"), "longitude": 1}))
        self.assertIsNone(A.latlon({"latitude": True, "longitude": 1}))
        self.assertEqual(A.latlon(ANCHOR), (40.9236, 9.5172))

    def test_iso_epoch(self):
        self.assertAlmostEqual(A.iso_epoch("1970-01-01T00:01:00.123Z"), 60.123, places=3)
        self.assertEqual(A.iso_epoch("1970-01-01T00:01:00Z"), 60)
        self.assertEqual(A.iso_epoch("1970-01-01T03:01:00+03:00"), 60)
        self.assertEqual(A.iso_epoch("1970-01-01T00:01:00+00:00"), 60)
        self.assertEqual(A.iso_epoch("1969-12-31T21:01:00-0300"), 60)
        self.assertIsNone(A.iso_epoch("x"))
        self.assertIsNone(A.iso_epoch(None))


class TestNumbers(unittest.TestCase):
    def test_finite_rejects_huge_int(self):
        self.assertIsNone(A.finite(10 ** 400))

    def test_out_text_never_shows_a_tie(self):
        self.assertEqual(A.out_text(40.3, 40), "40,3 m de 40 m")
        self.assertEqual(A.out_text(52.4, 40), "52 m de 40 m")
        self.assertEqual(A.out_text(40.01, 40), "40,1 m de 40 m")


class TestHttpHelpers(unittest.TestCase):
    def test_host_allowed(self):
        A.CFG["allowed_hosts"] = "openplotter,anchor.example.org"
        for h in ("192.168.1.101:8100", "100.112.32.19", "localhost:8100", "[::1]:8100",
                  "openplotter:8100", "anchor.example.org", "OPENPLOTTER:8100"):
            self.assertTrue(A.host_allowed(h), h)
        for h in (None, "", "evil.com", "evil.com:8100", "openplotter.evil.com", "localhost.", "0x7f000001"):
            self.assertFalse(A.host_allowed(h), h)

    def test_client_allowed(self):
        A.CFG["allowed_nets"] = "127.0.0.0/8,::1/128,192.168.0.0/16,100.64.0.0/10"
        for ip in ("127.0.0.1", "::1", "192.168.1.50", "100.112.32.19", "::ffff:192.168.1.5"):
            self.assertTrue(A.client_allowed(ip), ip)
        for ip in ("8.8.8.8", "10.1.2.3", "2001:db8::1", "garbage"):
            self.assertFalse(A.client_allowed(ip), ip)

    def test_forwarded_client(self):
        f = A.forwarded_client
        # no proxy: the socket address
        self.assertEqual(f("192.168.1.50", None), "192.168.1.50")
        self.assertEqual(f("127.0.0.1", ""), "127.0.0.1")
        # only a process on the Pi (loopback) may say who the client is
        self.assertEqual(f("192.168.1.50", "100.112.32.7"), "192.168.1.50")
        self.assertEqual(f("127.0.0.1", "100.112.32.7"), "100.112.32.7")
        self.assertEqual(f("::1", "100.112.32.7"), "100.112.32.7")
        # the last entry is the one the proxy saw; earlier ones come from the client
        self.assertEqual(f("127.0.0.1", "127.0.0.1, 8.8.8.8"), "8.8.8.8")
        self.assertEqual(f("127.0.0.1", "100.112.32.7:51234"), "100.112.32.7")
        self.assertEqual(f("127.0.0.1", "[fd7a:115c:a1e0::1]:443"), "fd7a:115c:a1e0::1")
        self.assertEqual(f("127.0.0.1", "garbage"), "")
        self.assertFalse(A.client_allowed(f("127.0.0.1", "garbage")))

    def test_num_in(self):
        self.assertIsNone(A.num_in({}, "radius", 5, 1000))
        self.assertEqual(A.num_in({"radius": 30}, "radius", 5, 1000), 30.0)
        for bad in ("abc", 2, 5000, True, float("inf"), [1]):
            with self.assertRaises(ValueError):
                A.num_in({"radius": bad}, "radius", 5, 1000)


class TestPluginNotification(Base):
    def test_no_anchor_no_alarm(self):
        self.notif("emergency")  # leftover after a raise
        self.assertEqual(self.run_tick(), [])
        self.a.on_disconnect()
        self.assertEqual(self.run_tick(A.mono() + 3600), [])

    def test_out_of_radius_and_silence_until_normal(self):
        self.anchored(radius=30, boat_m=35)
        self.notif("emergency")
        self.assertEqual(self.run_tick(), [("plugin_out", False)])
        self.assertEqual(self.a.silence(), 1)
        self.assertEqual(self.run_tick(), [("plugin_out", True)])
        self.boat(20)
        self.notif("normal")
        self.assertEqual(self.run_tick(), [])
        self.boat(35)
        self.notif("emergency")  # left the radius again: rings again
        self.assertEqual(self.run_tick(), [("plugin_out", False)])

    def test_silenced_drag_rings_again_when_moving_away(self):
        self.anchored(radius=30, boat_m=35)
        self.notif("emergency")
        self.run_tick()
        self.a.silence()
        self.boat(45)
        self.assertEqual(self.run_tick(), [("plugin_out", True)])
        self.boat(51)  # 16 m further than at silence time
        self.assertEqual(self.run_tick(), [("plugin_out", False)])

    def test_warning_then_out_rings_again(self):
        self.anchored(radius=30, boat_m=26, warn=24)
        self.notif("warn")
        self.assertEqual(self.run_tick(), [("plugin_warn", False)])
        self.a.silence()
        self.boat(33)
        self.notif("emergency")
        self.assertEqual(self.run_tick(), [("plugin_out", False)])

    def test_out_of_radius_is_alarm_even_if_plugin_state_is_warn(self):
        self.anchored(radius=30, boat_m=35, warn=24)
        self.notif("warn")
        c = self.causes()[0]
        self.assertEqual((c["id"], c["rank"], c["kind"]), ("plugin_out", 3, "alarm"))

    def test_alarm_rings_even_without_sound_in_method(self):
        # another app silenced the warning: the plugin keeps that method on the drag alarm
        self.anchored(radius=30, boat_m=35)
        self.notif("emergency", method=("visual",))
        self.assertTrue(self.causes()[0]["sound"])

    def test_warning_follows_method(self):
        self.anchored(radius=30, boat_m=26, warn=24)
        self.notif("warn", method=("visual",))
        self.assertFalse(self.causes()[0]["sound"])

    def test_stuck_no_position_is_ignored_while_gps_is_fresh(self):
        self.anchored()
        self.notif("emergency", msg=A.MSG_NOPOS)
        self.assertEqual(self.run_tick(), [])
        # and silencing nothing must not mute a later real drag
        self.a.silence()
        self.boat(35)
        self.notif("emergency")
        self.assertEqual(self.run_tick(), [("plugin_out", False)])

    def test_no_position_counts_when_gps_is_stale(self):
        self.anchored()
        self.notif("emergency", msg=A.MSG_NOPOS)
        later = A.mono() + A.CFG["pos_stale_s"] + 1
        ids = [c["id"] for c in self.causes(later)]
        self.assertIn("plugin_nopos", ids)
        self.assertIn("no_pos", ids)

    def test_incomplete(self):
        self.a.on_value("navigation.anchor.position", ANCHOR)
        self.boat(10)
        self.notif("alarm", msg=A.MSG_INCOMPLETE)
        self.assertEqual(self.run_tick(), [("plugin_incomplete", False)])


class TestOwnRadiusCheck(Base):
    """The plugin can stay quiet while the boat is outside the radius: stuck in "No position
    received" (same state, no new notification) or left at normal/warn. anchorscreen checks the
    radius itself after out_confirm_s."""

    def setUp(self):
        super().setUp()
        A.CFG["out_confirm_s"] = 10.0  # under pos_stale_s, so no_pos stays out of the way

    def test_out_after_gps_loss_with_stuck_no_position(self):
        self.anchored(radius=40, boat_m=20)
        self.notif("emergency", msg=A.MSG_NOPOS)  # GPS dropped; plugin never clears this
        t0 = A.mono()
        self.boat(80)  # GPS back, boat already dragged out
        self.assertEqual(self.run_tick(t0), [])  # not confirmed yet
        self.boat(82)
        self.assertEqual(self.run_tick(t0 + 11), [("backup_out", False)])

    def test_out_while_plugin_says_normal(self):
        self.anchored(radius=30, boat_m=10)
        self.notif("normal")
        t0 = A.mono()
        self.boat(35)
        self.run_tick(t0)
        c = self.causes(t0 + 11)
        self.assertEqual([(x["id"], x["rank"], x["sound"]) for x in c], [("backup_out", 4, True)])

    def test_keeps_ringing_when_plugin_swaps_to_no_position(self):
        self.anchored(radius=30, boat_m=35)
        self.notif("emergency")
        t0 = A.mono()
        self.run_tick(t0)
        self.run_tick(t0 + 1)
        self.notif("emergency", msg=A.MSG_NOPOS)  # GPS dropped while outside
        self.assertEqual(self.run_tick(t0 + 2), [("backup_out", False)])

    def test_silence_carries_over_from_plugin_to_own_check(self):
        self.anchored(radius=30, boat_m=35)
        self.notif("emergency")
        t0 = A.mono()
        self.run_tick(t0)
        self.a.silence()
        self.notif("emergency", msg=A.MSG_NOPOS)
        self.assertEqual(self.run_tick(t0 + 1), [("backup_out", True)])
        self.boat(51)  # but it still re-arms when the boat moves away
        self.assertEqual(self.run_tick(t0 + 2), [("backup_out", False)])

    def test_single_gps_jump_does_not_ring(self):
        self.anchored(radius=30, boat_m=10)
        self.notif("normal")
        t0 = A.mono()
        self.boat(60)
        self.run_tick(t0)
        self.boat(10)
        self.run_tick(t0 + 5)
        self.boat(60)
        self.assertEqual(self.run_tick(t0 + 11), [])  # the clock restarted at the second jump

    def test_no_duplicate_when_plugin_already_alarms(self):
        self.anchored(radius=30, boat_m=35)
        self.notif("emergency")
        t0 = A.mono()
        self.run_tick(t0)
        self.assertEqual(self.run_tick(t0 + 15), [("plugin_out", False)])


class TestFaultSilence(Base):
    def test_silenced_fault_rings_again_after_a_while(self):
        self.anchored()
        later = A.mono() + A.CFG["pos_stale_s"] + 1
        self.assertIn(("no_pos", False), self.run_tick(later))
        self.a.silence()
        self.assertIn(("no_pos", True), self.run_tick(later + 10))
        again = self.run_tick(later + 10 + A.CFG["silence_fault_s"])
        self.assertIn(("no_pos", False), again)


class TestWatchdogs(Base):
    def test_signalk_down(self):
        self.anchored()
        self.a.on_disconnect()
        now = A.mono()
        self.assertEqual([c["id"] for c in self.causes(now + 1)], [])
        self.assertEqual([c["id"] for c in self.causes(now + A.CFG["sk_lost_s"] + 1)], ["sk_down"])

    def test_flapping_signalk_still_alarms(self):
        # Signal K restarting in a loop: up 20 s (no data), down 2 s. Reconnecting must not
        # reset the GPS grace period.
        self.anchored()
        t = A.mono()
        for _ in range(3):
            self.a.on_disconnect()
            self.a.on_connect(auth=None, plugin=True)
        ids = [c["id"] for c in self.causes(t + A.CFG["pos_stale_s"] + 1)]
        self.assertIn("no_pos", ids)

    def test_signalk_auth(self):
        self.anchored()
        self.a.on_connect(auth="invalid", plugin=None)
        self.assertEqual([c["id"] for c in self.causes()], ["sk_auth"])

    def test_plugin_silent_and_backup_check(self):
        self.anchored(radius=30, boat_m=10)
        later = A.mono() + A.CFG["plugin_stale_s"] + 1
        self.a.pos_m = later  # GPS still fresh at that time
        self.assertEqual([c["id"] for c in self.causes(later)], ["plugin_silent"])
        self.a.on_value("navigation.position", north(45))
        self.a.pos_m = later
        self.assertEqual([c["id"] for c in self.causes(later)], ["plugin_silent", "backup_out"])

    def test_sound_failure_is_shown(self):
        self.anchored()
        with self.a.lock:
            c = self.a.evaluate(sound_err="aplay: device busy")
        self.assertEqual([(x["id"], x["sound"]) for x in c], [("no_sound", False)])


class TestBootGrace(Base):
    """Fundeado e o Pi liga: o Signal K leva ~45 s para responder. Sem carencia, a sirene de
    falha tocava antes dele subir. A carencia vale so logo depois do boot (uptime do sistema)
    e so ate a primeira conexao."""

    def setUp(self):
        super().setUp()
        A.CFG["boot_grace_s"] = 90.0
        A.CFG["sk_lost_s"] = 30.0
        A.CFG["pos_stale_s"] = 30.0
        A.CFG["plugin_stale_s"] = 90.0
        self.anchored(radius=40)
        self.a.save(force=True)

    def tearDown(self):
        A.CFG["boot_grace_s"] = 90.0

    def booted(self, ago, uptime=0.0):
        """Servico que partiu `ago` segundos atras, com o sistema ligado ha `uptime` s naquele
        momento (None = sem /proc/uptime), e a ancora lembrada do disco."""
        with mock.patch.object(A, "system_uptime", return_value=uptime):
            b = A.Anchor()
        for k in ("start_m", "pos_m", "sk_up_m", "radius_m", "last_save_m"):
            setattr(b, k, getattr(b, k) - ago)
        self.assertIsNotNone(b.anchor)
        return b

    def ids(self, b, at):
        with b.lock:
            return [c["id"] for c in b.evaluate(b.start_m + at)]

    def test_no_alarm_while_signalk_is_still_starting(self):
        b = self.booted(0)
        for t in (10, 31, 45, 60, 89):
            self.assertEqual(self.ids(b, t), [], t)
        self.assertEqual(self.ids(b, 91), ["sk_down"])

    def test_position_deadline_counts_from_the_first_connection(self):
        b = self.booted(36)
        b.on_connect(auth=None, plugin=True)     # Signal K answered 36 s after the start
        self.assertEqual(self.ids(b, 40), [])
        self.assertEqual(self.ids(b, 65), [])
        self.assertEqual(self.ids(b, 67), ["no_pos"])

    def test_normal_boot_with_gps_is_quiet(self):
        b = self.booted(36)
        b.on_connect(auth=None, plugin=True)
        b.on_value("navigation.position", north(10))
        b.on_value("navigation.anchor.currentRadius", 10)
        self.assertEqual(self.ids(b, 37), [])

    def test_no_grace_after_the_first_connection(self):
        b = self.booted(36)
        b.on_connect(auth=None, plugin=True)
        b.on_value("navigation.position", north(10))
        b.on_value("navigation.anchor.currentRadius", 10)
        b.on_disconnect()                        # lost right after: the usual 30 s again
        lost = A.mono()
        with b.lock:
            self.assertEqual([c["id"] for c in b.evaluate(lost + 29)], [])
            self.assertEqual([c["id"] for c in b.evaluate(lost + 31)], ["sk_down"])

    def test_late_first_connection_keeps_ringing(self):
        # Signal K came up only after the grace: "sem Signal K" was already ringing, and the
        # missing GPS must take over at once, with no quiet gap
        b = self.booted(120)
        self.assertEqual(self.ids(b, 119), ["sk_down"])
        b.on_connect(auth=None, plugin=True)
        self.assertEqual(self.ids(b, 121), ["no_pos"])

    def test_plugin_watch_waits_for_the_grace_too(self):
        A.CFG["boot_grace_s"] = 180.0
        b = self.booted(0)
        self.assertEqual(self.ids(b, 100), [])
        self.assertEqual(self.ids(b, 181), ["sk_down"])

    def test_grace_counts_from_the_boot_not_from_the_service(self):
        b = self.booted(0, uptime=11)            # the service starts 11 s after power-on
        self.assertEqual(self.ids(b, 78), [])
        self.assertEqual(self.ids(b, 80), ["sk_down"])  # 90 s of uptime

    def test_late_restart_has_no_grace(self):
        # Restart=always, install.sh or a crash hours after the boot, with Signal K down and the
        # anchor down: the usual 30 s, not 90
        b = self.booted(0, uptime=3600)
        self.assertEqual(self.ids(b, 29), [])
        self.assertEqual(self.ids(b, 31), ["sk_down"])

    def test_crash_loop_after_boot_never_extends_the_grace(self):
        # crashing every few seconds right after the boot: each restart gets only what is left
        b = self.booted(0, uptime=40)
        self.assertEqual(self.ids(b, 49), [])
        self.assertEqual(self.ids(b, 51), ["sk_down"])  # still 90 s of uptime
        b = self.booted(0, uptime=75)
        self.assertEqual(self.ids(b, 31), ["sk_down"])  # 15 s left: the normal 30 s apply

    def test_no_uptime_no_grace(self):
        b = self.booted(0, uptime=None)
        self.assertEqual(self.ids(b, 31), ["sk_down"])

    def test_system_uptime(self):
        f = os.path.join(self.tmp, "uptime")
        with open(f, "w") as fh:
            fh.write("123.45 456.78\n")
        self.assertEqual(A.system_uptime(f), 123.45)
        self.assertIsNone(A.system_uptime(os.path.join(self.tmp, "missing")))
        with open(f, "w") as fh:
            fh.write("junk")
        self.assertIsNone(A.system_uptime(f))

    def test_grace_never_shortens_the_normal_deadlines(self):
        A.CFG["boot_grace_s"] = 5.0
        b = self.booted(0)
        self.assertEqual(self.ids(b, 20), [])
        self.assertEqual(self.ids(b, 31), ["sk_down"])


class TestAnchorValues(Base):
    def test_new_drop_forgets_old_radius(self):
        self.anchored(radius=30)
        self.a.on_value("navigation.anchor.position", north(200))
        self.assertIsNone(self.a.max_radius)

    def test_old_radius_from_cache_is_ignored(self):
        # re-dropped near the same spot without a radius: Signal K still has the old maxRadius
        t = time.time()
        self.a.on_value("navigation.anchor.position", ANCHOR, ts=t)
        self.a.on_value("navigation.anchor.maxRadius", 30, ts=t - 600)
        self.assertIsNone(self.a.max_radius)
        self.a.on_value("navigation.anchor.maxRadius", 40, ts=t)
        self.assertEqual(self.a.max_radius, 40)
        self.a.on_value("navigation.anchor.position", ANCHOR, ts=t + 60)  # radius not republished
        self.assertIsNone(self.a.max_radius)

    def test_raise_clears(self):
        self.anchored()
        self.a.on_value("navigation.anchor.position", None)
        self.assertIsNone(self.a.anchor)
        self.assertIsNone(self.a.max_radius)

    def test_snapshot_404_keeps_watching(self):
        self.anchored()
        orig = A.sk_request
        A.sk_request = lambda *a, **k: (404, None)
        try:
            self.a.load_snapshot()
        finally:
            A.sk_request = orig
        self.assertIsNotNone(self.a.anchor)

    def test_snapshot_null_position_is_raise(self):
        self.anchored()
        orig = A.sk_request
        A.sk_request = lambda *a, **k: (200, {"position": {"value": None}})
        try:
            self.a.load_snapshot()
        finally:
            A.sk_request = orig
        self.assertIsNone(self.a.anchor)

    def test_stale_position_ignored(self):
        self.anchored()
        before = self.a.pos
        self.a.on_value("navigation.position", north(99), stale=True)
        self.assertEqual(self.a.pos, before)

    def test_bad_values_do_not_crash(self):
        for p, v in (("navigation.position", "x"), ("navigation.anchor.maxRadius", "abc"),
                     ("notifications.navigation.anchor", {"state": 5, "method": "sound"}),
                     ("notifications.navigation.anchor", None), (None, 1), ("navigation.anchor.bearingTrue", []),
                     ("navigation.anchor.position", {"latitude": 1})):
            self.a.on_value(p, v)
        self.causes()

    def test_republished_position_does_not_dirty_state(self):
        self.anchored()
        self.a.save(force=True)
        self.a.on_value("navigation.anchor.position", ANCHOR)
        self.a.on_value("navigation.anchor.maxRadius", 30.0)
        self.assertFalse(self.a.dirty_anchor)


class TestPersistence(Base):
    def test_remembers_anchor_across_restart(self):
        self.anchored(radius=42)
        self.a.save(force=True)
        with mock.patch.object(A, "system_uptime", return_value=3600.0):
            b = A.Anchor()
        self.assertEqual(b.anchor, (40.9236, 9.5172))
        self.assertEqual(b.max_radius, 42)
        # restarted without Signal K: it must complain, not stay silent
        with b.lock:
            ids = [c["id"] for c in b.evaluate(b.start_m + A.CFG["sk_lost_s"] + 1)]
        self.assertEqual(ids, ["sk_down"])

    def test_corrupt_state_file(self):
        with open(A.CFG["state_file"], "w") as f:
            f.write("{nope")
        self.assertIsNone(A.Anchor().anchor)


class TestSounds(unittest.TestCase):
    def test_wavs_are_valid(self):
        d = tempfile.mkdtemp()
        files = A.build_sounds(d)
        self.assertEqual(sorted(files), ["alarm", "fault", "warn"])
        for path in files.values():
            w = wave.open(path, "rb")
            try:
                self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, A.RATE))
                self.assertGreater(w.getnframes(), A.RATE)  # at least 1 s per loop
            finally:
                w.close()




class FakeAplay:
    """aplay de mentira: termina na hora com rc/stderr, ou nunca (hang), ou nem com kill (stuck)."""

    def __init__(self, rc=0, err=b"", hang=False, stuck=False):
        self.rc, self.hang, self.stuck = rc, hang or stuck, stuck
        self.stderr = io.BytesIO(err)
        self.killed = False
        self.returncode = None if self.hang else rc

    def poll(self):
        return self.returncode

    def kill(self):
        self.killed = True
        if not self.stuck:
            self.returncode = -9

    terminate = kill

    def wait(self, t=None):
        if self.returncode is None:
            raise A.subprocess.TimeoutExpired("aplay", t)
        return self.returncode


class TestSoundSelfTest(unittest.TestCase):
    """Autoteste silencioso: "ok" tem que querer dizer que o dispositivo abre, nao so que nada
    falhou ainda. Nada audivel: so o selftest.wav (silencio) passa pelo player."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = {k: A.CFG[k] for k in ("sound_dir", "audio_device", "audio_player")}
        A.CFG.update({"sound_dir": self.tmp, "audio_device": "plughw:CARD=Headphones,DEV=0",
                      "audio_player": "aplay-that-does-not-exist"})
        self.s = self.sound()
        self.calls = []

    def sound(self):
        s = A.Sound()
        s.shutdown()                # sem a thread: o teste chama os metodos
        s.thread.join(2)
        s.stop_ev.clear()
        s.thread = threading.current_thread()  # "viva" para o status()
        s.player, s.fixed_error, s.error = "/usr/bin/aplay", None, None
        return s

    def tearDown(self):
        A.CFG.update(self.saved)

    def fake(self, **kw):
        procs = []

        def popen(cmd, **_):
            self.calls.append(list(cmd))
            p = FakeAplay(**kw)
            procs.append(p)
            return p
        self.s.popen = popen
        return procs

    def test_selftest_file_is_short_silence(self):
        w = wave.open(A.build_selftest(self.tmp), "rb")
        try:
            frames = w.readframes(w.getnframes())
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, A.RATE))
            self.assertAlmostEqual(w.getnframes() / A.RATE, 0.2, places=2)
            self.assertEqual(frames, b"\x00" * len(frames))
        finally:
            w.close()

    def test_ok_only_after_the_device_really_played(self):
        self.assertIsNone(self.s.status()["verified"])
        self.assertTrue(self.s._selftest_due(A.mono()))
        self.fake(rc=0)
        self.assertTrue(self.s.selftest())
        st = self.s.status()
        self.assertEqual((st["ok"], st["verified"], st["error"]), (True, True, None))
        self.assertEqual(self.calls, [["/usr/bin/aplay", "-q", "-D", "plughw:CARD=Headphones,DEV=0",
                                       self.s.selftest_file]])
        self.assertTrue(self.calls[0][-1].endswith("selftest.wav"))
        self.assertFalse(self.s._selftest_due(A.mono() + 3600))  # passed: never again

    def test_busy_device_shows_as_no_sound(self):
        self.fake(rc=1, err=b"aplay: main:850: audio open error: Device or resource busy")
        self.assertFalse(self.s.selftest())
        st = self.s.status()
        self.assertFalse(st["ok"])
        self.assertFalse(st["verified"])
        self.assertIn("Device or resource busy", st["error"])

    def test_hung_device_is_killed_in_time(self):
        procs = self.fake(hang=True)
        t = time.monotonic()
        self.assertFalse(self.s.selftest())
        self.assertLess(time.monotonic() - t, A.SELFTEST_TIMEOUT_S + 1)
        self.assertTrue(procs[0].killed)
        self.assertIn("não terminou", self.s.status()["error"])

    def test_aplay_that_survives_kill_does_not_hold_the_thread(self):
        procs = self.fake(stuck=True)          # state D: not even SIGKILL ends it
        t = time.monotonic()
        self.assertFalse(self.s.selftest())
        self.assertLess(time.monotonic() - t, A.SELFTEST_TIMEOUT_S + 3)
        self.assertTrue(procs[0].killed)
        self.assertFalse(self.s.status()["ok"])

    def test_alarm_during_the_selftest_comes_first(self):
        procs = self.fake(hang=True)
        self.s.set("alarm")
        t = time.monotonic()
        self.assertIsNone(self.s.selftest())   # interrupted, no verdict
        self.assertLess(time.monotonic() - t, 0.5)
        self.assertTrue(procs[0].killed)
        self.assertIsNone(self.s.status()["verified"])
        self.assertTrue(self.s.status()["ok"])

    def test_failed_selftest_is_retried_then_clears(self):
        self.fake(rc=1, err=b"no such device")
        self.s.selftest()
        t = self.s.selftest_m
        self.assertFalse(self.s._selftest_due(t + A.SELFTEST_RETRY_S - 1))
        self.assertTrue(self.s._selftest_due(t + A.SELFTEST_RETRY_S + 1))
        self.fake(rc=0)
        self.s.selftest()
        self.assertTrue(self.s.status()["ok"])

    def test_selftest_never_hides_missing_alarm_sounds(self):
        # disco cheio: os WAVs do alarme nao foram gravados, mas 0,2 s de silencio coube
        with mock.patch.object(A, "build_sounds", side_effect=OSError(28, "No space left on device")):
            s = A.Sound()
        s.shutdown()
        s.thread.join(2)
        s.stop_ev.clear()
        s.thread = threading.current_thread()
        s.player = "/usr/bin/aplay"
        self.s = s
        self.assertEqual(s.files, {})
        self.assertFalse(s._selftest_due(A.mono()))
        self.fake(rc=0)
        s.selftest()                           # even if it ran and passed
        st = s.status()
        self.assertFalse(st["ok"])
        self.assertIsNone(st["verified"])
        self.assertIn("No space left", st["error"])
        s.files = {"alarm": "x"}               # some sounds missing also counts
        s.fixed_error = None
        self.assertFalse(s.status()["ok"])

    def test_no_selftest_for_other_players(self):
        self.s.player = "/usr/bin/paplay"
        self.assertFalse(self.s._selftest_due(A.mono()))


class InstallTest(unittest.TestCase):
    def test_install_copies_every_page(self):
        # 0.3.0 shipped kiosk.html but install.sh copied only index.html
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "install.sh"), encoding="utf-8") as f:
            script = f.read()
        if 'static/*.html' in script:
            return
        for name in os.listdir(os.path.join(root, "static")):
            self.assertIn("static/" + name, script)

if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------------------
# Kiosk (DSI). xrandr, xset and Chromium are fakes: nothing touches a real display.
# ---------------------------------------------------------------------------------------
XRANDR_TV_AND_DSI = ("Monitors: 2\n"
                     " 0: +*HDMI-2 1920/509x1080/286+0+0  HDMI-2\n"
                     " 1: +DSI-1 800/155x480/86+1920+0  DSI-1\n")
XRANDR_DSI_ONLY = "Monitors: 1\n 0: +*DSI-1 800/155x480/86+0+0  DSI-1\n"


class FakeProc:
    n = 0

    def __init__(self):
        FakeProc.n += 1
        self.pid = 1000 + FakeProc.n
        self.alive = True

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.alive = False

    kill = terminate

    def wait(self, t=None):
        self.alive = False
        return 0


class TestKioskHelpers(unittest.TestCase):
    def test_parse_monitors(self):
        self.assertEqual(A.parse_monitors(XRANDR_TV_AND_DSI, "DSI"), [1920, 0, 800, 480])
        self.assertEqual(A.parse_monitors(XRANDR_DSI_ONLY, "DSI"), [0, 0, 800, 480])
        self.assertIsNone(A.parse_monitors(XRANDR_TV_AND_DSI, "DP"))
        self.assertIsNone(A.parse_monitors("", "DSI"))

    def test_mode_table(self):
        # (anchor down, alarm, wind screen open) -> what anchorscreen shows on the DSI
        self.assertIsNone(A.kiosk_mode(False, False, False))
        self.assertIsNone(A.kiosk_mode(False, True, True))    # leftover alarm without anchor
        self.assertEqual(A.kiosk_mode(True, False, False), "full")
        self.assertEqual(A.kiosk_mode(True, False, True), "split")  # wind and anchor side by side
        self.assertEqual(A.kiosk_mode(True, True, True), "alarm")
        self.assertEqual(A.kiosk_mode(True, True, False), "alarm")

    def test_placed_ok(self):
        g = [1920, 0, 800, 480]
        on_dsi = {"x": 1920, "y": 0, "ow": 800, "oh": 480, "sw": 800, "sh": 480, "dpr": 1}
        on_tv = {"x": 0, "y": 0, "ow": 800, "oh": 480, "sw": 1920, "sh": 1080, "dpr": 1}
        self.assertTrue(A.placed_ok(on_dsi, g))
        self.assertFalse(A.placed_ok(on_tv, g))
        self.assertTrue(A.placed_ok({"x": "?"}, g))  # odd report: leave it alone


class TestKiosk(Base):
    def setUp(self):
        super().setUp()
        self.t = 1000.0
        self.xrandr = XRANDR_TV_AND_DSI
        self.calls, self.launched = [], []
        self.wind = os.path.join(self.tmp, "wind_active")
        self.screen_flag = os.path.join(self.tmp, "anchor_screen")
        A.CFG.update({"kiosk": True, "wind_flag": self.wind, "backlight": "off", "geometry": "",
                      "monitor": "DSI", "no_dpms": True, "http_port": 8100, "flag_screen": self.screen_flag})
        self.k = A.Kiosk(self.a, run=self.fake_run, popen=self.fake_popen, clock=lambda: self.t)
        self.k._browser = lambda: "chromium"

    def fake_run(self, args, **kw):
        self.calls.append(list(args))

        class R:
            stdout = self.xrandr if args[0] == "xrandr" else ""
        return R()

    def fake_popen(self, args, **kw):
        p = FakeProc()
        self.launched.append((args, p))
        return p

    def step(self, secs=1.0, n=1):
        for _ in range(n):
            self.t += secs
            self.k.tick()

    def set_wind(self, on):
        if on:
            open(self.wind, "w").close()
        elif os.path.exists(self.wind):
            os.remove(self.wind)

    def alive(self):
        return self.k.proc is not None and self.k.proc.alive

    def test_never_changes_video_mode(self):
        self.anchored()
        self.step(n=5)
        self.xrandr = XRANDR_DSI_ONLY
        self.step(n=5)
        for c in self.calls:
            if c[0] == "xrandr":
                self.assertEqual(c, ["xrandr", "--current", "--listmonitors"])

    def test_opens_full_screen_on_the_dsi_when_anchored(self):
        self.step()
        self.assertEqual(self.launched, [])
        self.anchored()
        self.step()
        self.assertEqual(len(self.launched), 1)
        args = self.launched[0][0]
        self.assertIn("--kiosk", args)
        self.assertIn("--window-position=1920,0", args)
        self.assertIn("--window-size=800,480", args)
        self.assertIn("--app=http://localhost:8100/kiosk", args)
        self.assertIn(["xset", "dpms", "force", "on"], self.calls)
        self.step(n=20)
        self.assertEqual(len(self.launched), 1)  # stays open, no flicker

    def silence(self):
        with self.a.lock:
            self.a.sounding = None
            self.a.causes = [{"id": "plugin_out", "silenced": True}]

    def clear(self):
        with self.a.lock:
            self.a.sounding = None
            self.a.causes = []

    def alarm(self):
        with self.a.lock:
            self.a.sounding = "alarm"
            self.a.causes = [{"id": "plugin_out", "silenced": False}]

    def test_split_alarm_and_back_in_the_same_window(self):
        self.set_wind(True)
        self.anchored()
        self.step()
        self.assertEqual(self.k.screen(), "split")
        self.alarm()
        self.step()
        self.assertEqual(self.k.screen(), "alarm")
        self.silence()
        self.step()
        self.assertEqual(self.k.screen(), "split")   # silenced: back to side by side at once
        self.set_wind(False)
        self.step()
        self.assertEqual(self.k.screen(), "full")
        self.assertEqual(len(self.launched), 1)      # one window the whole time, no flicker
        self.assertTrue(self.alive())

    def test_alarm_that_clears_by_itself_is_held_to_avoid_flicker(self):
        self.set_wind(True)
        self.anchored()
        self.step()
        self.alarm()
        self.step()
        self.clear()                                 # boat back inside the radius
        self.step(n=5)
        self.assertEqual(self.k.screen(), "alarm")
        self.step(n=15)
        self.assertEqual(self.k.screen(), "split")
        self.assertEqual(len(self.launched), 1)

    def test_stale_wind_flag_is_ignored(self):
        self.set_wind(True)
        old = time.time() - 300                      # windscreen died without removing it
        os.utime(self.wind, (old, old))
        self.anchored()
        self.step()
        self.assertEqual(self.k.screen(), "full")

    def test_screen_flag_only_while_our_window_is_up(self):
        self.step()
        self.assertFalse(os.path.exists(self.screen_flag))
        self.anchored()
        self.step()
        self.assertTrue(os.path.exists(self.screen_flag))   # windscreen leaves the DSI to us
        self.a.on_value("navigation.anchor.position", None)
        self.step()
        self.assertFalse(os.path.exists(self.screen_flag))

    def test_no_screen_flag_without_a_window(self):
        A.CFG["kiosk"] = False                                # phones only
        self.anchored()
        self.step(n=3)
        self.assertFalse(os.path.exists(self.screen_flag))   # windscreen keeps showing the wind

    def test_screen_flag_dropped_when_chromium_never_opens(self):
        self.k._browser = lambda: None
        self.anchored()
        self.step()
        self.assertTrue(os.path.exists(self.screen_flag))   # grace while (re)opening
        self.step(n=31)
        self.assertFalse(os.path.exists(self.screen_flag))

    def test_screen_jumps_to_alarm_at_once(self):
        self.set_wind(True)
        self.anchored()
        self.step()
        self.assertEqual(self.k.screen(alarm=True), "alarm")
        self.assertEqual(self.k.screen(alarm=False), "split")

    def test_anchor_flag_is_renewed(self):
        flag = os.path.join(self.tmp, "anchor_active")
        A.set_flag(flag, True)
        old = time.time() - 30
        os.utime(flag, (old, old))
        A.set_flag(flag, True)
        self.assertLess(time.time() - os.stat(flag).st_mtime, 5)
        A.set_flag(flag, False)
        self.assertFalse(os.path.exists(flag))

    def test_raise_closes(self):
        self.anchored()
        self.step()
        self.a.on_value("navigation.anchor.position", None)
        self.step()
        self.assertFalse(self.alive())

    def test_crashed_browser_is_reopened(self):
        self.anchored()
        self.step()
        self.step(n=100)                          # ran fine for a while
        self.k.proc.alive = False
        self.step()
        self.assertEqual(len(self.launched), 2)   # had been fine: reopens right away

    def test_browser_that_keeps_crashing_backs_off(self):
        self.anchored()
        self.step()
        self.k.proc.alive = False                 # dies right away
        self.step(n=20)
        self.assertEqual(len(self.launched), 1)   # 30 s, not 15
        self.step(n=12)
        self.assertEqual(len(self.launched), 2)

    def test_tv_hotplug_moves_the_dsi(self):
        self.anchored()
        self.step()
        self.xrandr = XRANDR_DSI_ONLY             # TV off: the DSI is now at 0,0
        self.step(n=4)
        self.assertEqual(len(self.launched), 2)
        self.assertIn("--window-position=0,0", self.launched[1][0])

    def xrandr_reads(self):
        return sum(1 for c in self.calls if c[0] == "xrandr")

    def drm(self, hdmi):
        d = os.path.join(self.tmp, "drm")
        for name, st in (("card1-HDMI-A-2", hdmi), ("card1-DSI-1", "connected")):
            os.makedirs(os.path.join(d, name), exist_ok=True)
            with open(os.path.join(d, name, "status"), "w") as f:
                f.write(st + "\n")
        self.k.drm_glob = os.path.join(d, "card*-*", "status")

    def test_xrandr_only_when_a_connector_changes(self):
        self.drm("connected")
        self.anchored()
        self.step()
        self.step(n=40)                           # settle, then quiet
        before = self.xrandr_reads()
        self.step(n=15)                           # nothing changed: no xrandr (fallback is 30 s)
        self.assertEqual(self.xrandr_reads(), before)
        self.drm("disconnected")                  # TV off
        self.xrandr = XRANDR_DSI_ONLY
        self.step(n=4)
        self.assertEqual(len(self.launched), 2)
        self.assertIn("--window-position=0,0", self.launched[1][0])

    def test_xrandr_fallback_every_30_s(self):
        self.drm("connected")
        self.anchored()
        self.step(n=40)
        self.xrandr = XRANDR_DSI_ONLY             # layout changed without a hotplug event
        self.step(n=33)
        self.assertEqual(len(self.launched), 2)

    def test_window_thrown_to_the_tv_is_reopened(self):
        self.anchored()
        self.step()
        self.step(n=5)
        on_tv = {"x": 0, "y": 0, "ow": 800, "oh": 480, "sw": 1920, "sh": 1080, "dpr": 1}
        for _ in range(6):
            self.k.report_where(on_tv)
            self.step()
        self.assertEqual(len(self.launched), 2)

    def test_kiosk_off_still_wakes_the_screen(self):
        A.CFG["kiosk"] = False
        self.anchored()
        self.step(n=12)
        self.assertEqual(self.launched, [])
        self.assertIn(["xset", "dpms", "force", "on"], self.calls)


class TestBehindProxy(unittest.TestCase):
    """The page behind a reverse proxy on the Pi (Caddy with the domain): every connection comes
    from 127.0.0.1, so the client is the X-Forwarded-For and only the kiosk counts as local."""

    @classmethod
    def setUpClass(cls):
        import http.client
        import threading
        cls.http = http.client
        cls.tmp = tempfile.mkdtemp()
        cls.saved = {k: A.CFG[k] for k in ("state_file", "allowed_nets", "allowed_hosts")}
        A.CFG["state_file"] = os.path.join(cls.tmp, "state.json")
        A.CFG["allowed_nets"] = "127.0.0.0/8,::1/128,192.168.0.0/16,100.64.0.0/10"
        A.CFG["allowed_hosts"] = "anchor.example.org"
        anchor = A.Anchor()

        class Kiosk:
            where = []

            def screen(self, ringing):
                return "full"

            def report_where(self, w):
                self.where.append(w)

        cls.kiosk = Kiosk()
        cls.srv = A.Server(("127.0.0.1", 0), A.make_handler(anchor, A.Sound(), cls.kiosk))
        cls.port = cls.srv.server_address[1]
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        A.CFG.update(cls.saved)
        import shutil
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, xff=None, body=None, host="anchor.example.org", extra=()):
        c = self.http.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        c.putheader("Host", host)
        if xff is not None:
            c.putheader("X-Forwarded-For", xff)
        for k, v in extra:
            c.putheader(k, v)
        if body is not None:
            c.putheader("X-Anchorscreen", "1")
            c.putheader("Content-Type", "application/json")
            c.putheader("Content-Length", str(len(body)))
        c.endheaders(body.encode() if body is not None else None)
        r = c.getresponse()
        r.read()
        c.close()
        return r.status

    def test_kiosk_page_only_for_the_pi_itself(self):
        self.assertEqual(self.req("GET", "/kiosk"), 200)
        self.assertEqual(self.req("GET", "/kiosk", xff="100.112.32.7"), 403)

    def test_client_network_checked_on_the_forwarded_address(self):
        self.assertEqual(self.req("GET", "/", xff="100.112.32.7"), 200)
        self.assertEqual(self.req("GET", "/", xff="8.8.8.8"), 403)
        self.assertEqual(self.req("GET", "/", xff="100.112.32.7, 8.8.8.8"), 403)
        self.assertEqual(self.req("GET", "/", xff="garbage"), 403)

    def test_any_proxy_header_means_not_the_kiosk(self):
        for h in (("Forwarded", "for=100.112.32.7"), ("X-Real-IP", "100.112.32.7"), ("X-Forwarded-For", "")):
            self.assertEqual(self.req("GET", "/kiosk", extra=[h]), 403, h)

    def test_two_forwarded_headers_use_the_last_entry(self):
        extra = [("X-Forwarded-For", "100.112.32.7")]
        self.assertEqual(self.req("GET", "/", xff="100.112.32.9", extra=extra), 200)
        extra = [("X-Forwarded-For", "8.8.8.8")]
        self.assertEqual(self.req("GET", "/", xff="100.112.32.9", extra=extra), 403)

    def test_unknown_host_still_refused(self):
        self.assertEqual(self.req("GET", "/", xff="100.112.32.7", host="evil.com"), 421)

    def test_where_only_from_the_kiosk(self):
        w = '{"x":0,"y":0,"ow":800,"oh":480,"sw":800,"sh":480,"dpr":1}'
        n = len(self.kiosk.where)
        self.assertEqual(self.req("POST", "/api/where", xff="100.112.32.7", body=w), 403)
        self.assertEqual(len(self.kiosk.where), n)
        self.assertEqual(self.req("POST", "/api/where", body=w), 200)
        self.assertEqual(len(self.kiosk.where), n + 1)



if __name__ == "__main__":
    unittest.main()
