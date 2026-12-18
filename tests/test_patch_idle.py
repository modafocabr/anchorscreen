#!/usr/bin/env python3
# Tests for tools/patch_idle.py (lines added to windscreen's screen-idle.sh)
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import patch_idle as P  # noqa: E402

# the parts of windscreen's tools/screen-idle.sh the patch looks for
SCRIPT = """#!/bin/bash
aplica_brilho() {
  local pct val
  pct=$(pct_por_elev "$(elevacao_sol)")
  val=$(awk -v p="$pct" 'BEGIN{print p}')
}
while true; do
  idle=$(xprintidle 2>/dev/null) || { sleep 2; continue; }
  [ -f /dev/shm/wind_active ] && idle=0   # windscreen: tela de vento aberta, nao apaga
  sleep 1
done"""


class PatchIdleTest(unittest.TestCase):
    def test_adds_both_lines_after_their_anchors(self):
        out = P.patch(SCRIPT, 25).split("\n")
        i = [n for n, l in enumerate(out) if "pct=$(pct_por_elev" in l][0]
        self.assertIn(P.MARK_BRIGHT, out[i + 1])
        self.assertIn("m=25", out[i + 1])
        self.assertIn("/dev/shm/wind_active", out[i + 1])
        self.assertIn("/dev/shm/anchor_screen", out[i + 1])
        self.assertTrue(out[i + 1].startswith("  if "))
        j = [n for n, l in enumerate(out) if "idle=$(xprintidle" in l][0]
        self.assertIn(P.MARK_IDLE, out[j + 1])

    def test_running_again_changes_nothing(self):
        once = P.patch(SCRIPT, 25)
        self.assertEqual(P.patch(once, 25), once)

    def test_new_value_replaces_the_old_line(self):
        out = P.patch(P.patch(SCRIPT, 25), 40)
        self.assertEqual(out.count(P.MARK_BRIGHT), 1)
        self.assertIn("m=40", out)
        self.assertNotIn("m=25", out)

    def test_zero_removes_the_brightness_line(self):
        out = P.patch(P.patch(SCRIPT, 25), 0)
        self.assertNotIn(P.MARK_BRIGHT, out)
        self.assertIn(P.MARK_IDLE, out)

    def test_old_install_gets_only_the_new_line(self):
        old = P.patch(SCRIPT, 0)  # 0.3.x left only the idle line
        out = P.patch(old, 25)
        self.assertEqual(out.count(P.MARK_IDLE), 1)
        self.assertEqual(out.count(P.MARK_BRIGHT), 1)

    def test_unknown_script_is_refused(self):
        with self.assertRaises(ValueError):
            P.patch("echo hi", 25)

    def test_script_without_sun_brightness_keeps_the_screen_on(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "idle.sh")
        with open(p, "w") as f:
            f.write("while true; do\n  idle=$(xprintidle)\ndone\n")
        err = sys.stderr
        sys.stderr = open(os.devnull, "w")
        try:
            self.assertEqual(P.main(["x", p, "25"]), 0)
        finally:
            sys.stderr.close()
            sys.stderr = err
        with open(p) as f:
            text = f.read()
        self.assertIn(P.MARK_IDLE, text)
        self.assertNotIn(P.MARK_BRIGHT, text)

    def test_uninstall_markers_match(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("install.sh", "uninstall.sh"):
            with open(os.path.join(root, name), encoding="utf-8") as f:
                self.assertIn(P.MARK_IDLE, f.read(), name)
        with open(os.path.join(root, "uninstall.sh"), encoding="utf-8") as f:
            self.assertIn(P.MARK_BRIGHT, f.read())


if __name__ == "__main__":
    unittest.main()
