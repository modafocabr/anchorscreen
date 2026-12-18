#!/usr/bin/env python3
"""Adds anchorscreen's lines to windscreen's screen-idle.sh (backlight script).

- keeps the DSI on while the anchor is down (/dev/shm/anchor_active)
- a minimum brightness while the wind or anchor screen is on the DSI
  (/dev/shm/wind_active or /dev/shm/anchor_screen); without them the
  brightness is left to the script (sun elevation)

Usage: patch_idle.py <script> <min_pct>   (min_pct 0 = no brightness line)
Exit 0 and prints "changed" or "unchanged"; exit 1 with a message on stderr
when the script doesn't look like screen-idle.sh (nothing written).
"""
import sys

MARK_IDLE = "# anchorscreen: ancora no fundo, nao apaga"
MARK_BRIGHT = "# anchorscreen: vento ou ancora na DSI, brilho minimo"


def idle_line(indent):
    return indent + "[ -f /dev/shm/anchor_active ] && idle=0   " + MARK_IDLE


def bright_line(indent, pct):
    return (indent + "if [ -f /dev/shm/wind_active ] || [ -f /dev/shm/anchor_screen ]; then "
            "pct=$(awk -v p=\"$pct\" -v m=%d 'BEGIN{print ((p<m)?m:p)}'); fi   " % pct + MARK_BRIGHT)


def patch(text, min_pct):
    """Returns the new text. Raises ValueError if an anchor line can't be placed."""
    lines = [l for l in text.split("\n") if MARK_BRIGHT not in l]
    out = []
    has_idle = any(MARK_IDLE in l for l in lines)
    idle_done = has_idle
    bright_done = min_pct <= 0
    for l in lines:
        out.append(l)
        indent = l[: len(l) - len(l.lstrip())]
        if not idle_done and "idle=$(xprintidle" in l:
            out.append(idle_line(indent))
            idle_done = True
        if not bright_done and "pct=$(pct_por_elev" in l:
            out.append(bright_line(indent, min_pct))
            bright_done = True
    if not idle_done:
        raise ValueError("xprintidle line not found")
    if not bright_done:
        raise ValueError("brightness line (pct=$(pct_por_elev ...)) not found")
    return "\n".join(out)


def main(argv):
    path, min_pct = argv[1], int(argv[2])
    min_pct = max(0, min(100, min_pct))
    with open(path) as f:
        text = f.read()
    try:
        new = patch(text, min_pct)
    except ValueError as e:
        if min_pct <= 0 or "brightness" not in str(e):
            sys.stderr.write("%s in %s, nothing changed\n" % (e, path))
            return 1
        # older/custom script without the sun brightness: keep the screen on, no minimum
        sys.stderr.write("%s in %s: no minimum brightness\n" % (e, path))
        new = patch(text, 0)
    if new == text:
        print("unchanged")
        return 0
    with open(path, "w") as f:
        f.write(new)
    print("changed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
