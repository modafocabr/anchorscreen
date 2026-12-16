#!/bin/bash
# anchorscreen - installer / instalador
# Usage / Uso:  bash install.sh      (as the desktop user, e.g. pi; it calls sudo when needed)
# Update / Atualizar:  git pull && bash install.sh   (keeps anchorscreen.env, sk-token and the saved state)
set -e

RUN_USER="${SUDO_USER:-${USER:-$(id -un)}}"
if [ "$RUN_USER" = root ]; then
  echo "Run it as the desktop user (e.g. pi), not as root: the service and Chromium must run as that user."
  exit 1
fi
HOME_DIR="$(getent passwd "$RUN_USER" | cut -d: -f6)"
DEST="${AS_DEST:-$HOME_DIR/anchorscreen}"
SRC="$(cd "$(dirname "$0")" && pwd)"
IDLE="${AS_IDLE_SCRIPT:-$HOME_DIR/screen-idle.sh}"
MARK="# anchorscreen: ancora no fundo, nao apaga"

# runs as the desktop user even when the script was started with sudo
as_user() {
  if [ "$(id -u)" = 0 ] && [ "$RUN_USER" != root ]; then sudo -u "$RUN_USER" -H "$@"; else "$@"; fi
}

echo "== anchorscreen: installing for user '$RUN_USER' into $DEST =="

python3 - <<'EOF'
import sys
if sys.version_info < (3, 7):
    sys.exit("Python 3.7+ required, found " + sys.version)
print("python3 ok:", sys.version.split()[0])
EOF

if command -v chromium-browser >/dev/null || command -v chromium >/dev/null; then
  echo "chromium ok"
else
  echo "WARNING: chromium not found - the screen won't open by itself (the page is still served on the network)"
fi
command -v xset >/dev/null || echo "WARNING: xset not found (apt install x11-xserver-utils) - X may blank the screen"
command -v xrandr >/dev/null || echo "WARNING: xrandr not found - set AS_GEOMETRY in anchorscreen.env"
command -v xdotool >/dev/null || echo "note: xdotool not found (optional, apt install xdotool) - helps keep the alarm window above windscreen's"
if command -v aplay >/dev/null; then
  echo "aplay ok"
else
  echo "WARNING: aplay not found (apt install alsa-utils) - THE ALARM WILL NOT SOUND ON THE PI"
fi
if ! id -nG "$RUN_USER" | tr ' ' '\n' | grep -qx audio; then
  echo "WARNING: user '$RUN_USER' is not in the 'audio' group - aplay may fail (sudo usermod -aG audio $RUN_USER)"
fi
if pgrep -x labwc >/dev/null || pgrep -x wayfire >/dev/null; then
  echo "WARNING: Wayland desktop detected. The anchorscreen kiosk needs X11 (xrandr/xset):"
  echo "         sudo raspi-config -> Advanced Options -> Wayland -> X11, then reboot"
fi

# files
mkdir -p "$DEST/static"
if [ "$SRC" != "$DEST" ]; then
  cp "$SRC/anchorscreen.py" "$DEST/"
  cp "$SRC/static/index.html" "$DEST/static/"
  cp "$SRC/uninstall.sh" "$DEST/" 2>/dev/null || true
fi
[ -f "$DEST/anchorscreen.env" ] || cp "$SRC/anchorscreen.env.example" "$DEST/anchorscreen.env" 2>/dev/null || touch "$DEST/anchorscreen.env"
chown -R "$RUN_USER": "$DEST" 2>/dev/null || true
chmod +x "$DEST/anchorscreen.py"
[ -f "$DEST/sk-token" ] && chmod 600 "$DEST/sk-token"
echo "files in $DEST"

# port already taken by something else?
PORT=$(sed -n 's/^AS_HTTP_PORT=//p' "$DEST/anchorscreen.env" | tail -1)
PORT="${PORT:-8100}"
if ! systemctl is-active --quiet anchorscreen.service 2>/dev/null && command -v ss >/dev/null \
   && ss -ltnH "sport = :$PORT" 2>/dev/null | grep -q .; then
  echo "WARNING: port $PORT is already in use by another program - set AS_HTTP_PORT in $DEST/anchorscreen.env"
fi

# systemd service
sudo tee /etc/systemd/system/anchorscreen.service >/dev/null <<EOF
[Unit]
Description=Anchor alarm screen for Signal K (anchorscreen)
After=network.target signalk.service

[Service]
User=$RUN_USER
WorkingDirectory=$DEST
Environment=PYTHONUNBUFFERED=1
Environment=DISPLAY=:0
Environment=XAUTHORITY=$HOME_DIR/.Xauthority
EnvironmentFile=-$DEST/anchorscreen.env
ExecStart=/usr/bin/python3 $DEST/anchorscreen.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable anchorscreen.service >/dev/null 2>&1
sudo systemctl restart anchorscreen.service
echo "service anchorscreen running"

# optional: custom backlight idle script (windscreen's tools/screen-idle.sh): keep the DSI on
# while the anchor is down
if [ -f "$IDLE" ]; then
  if grep -qF "$MARK" "$IDLE"; then
    echo "$IDLE already patched"
  else
    as_user cp "$IDLE" "$IDLE.bak-anchorscreen"
    if as_user python3 - "$IDLE" "$MARK" <<'EOF'
import sys
path, mark = sys.argv[1], sys.argv[2]
lines = open(path).read().split("\n")
out, done = [], False
for l in lines:
    out.append(l)
    if not done and "idle=$(xprintidle" in l:
        indent = l[: len(l) - len(l.lstrip())]
        out.append(indent + "[ -f /dev/shm/anchor_active ] && idle=0   " + mark)
        done = True
if not done:
    sys.exit("xprintidle line not found in " + path + ", nothing changed")
open(path, "w").write("\n".join(out))
print("patched " + path + " (backup: " + path + ".bak-anchorscreen)")
EOF
    then
      if bash -n "$IDLE"; then
        # only the running script (started as "bash $IDLE" by the autostart), not an editor
        pkill -u "$RUN_USER" -f "bash $IDLE" || true
        sleep 1
        as_user setsid "$IDLE" >/dev/null 2>&1 < /dev/null &
        echo "$IDLE restarted"
      else
        as_user cp "$IDLE.bak-anchorscreen" "$IDLE"
        echo "WARNING: $IDLE had a syntax error after the change - restored the backup"
      fi
    else
      echo "WARNING: could not patch $IDLE - add this line after the xprintidle line yourself:"
      echo "         [ -f /dev/shm/anchor_active ] && idle=0   $MARK"
    fi
  fi
else
  echo "no $IDLE found - skipped (only needed if you use a custom backlight idle script)"
fi

sleep 2
IP=$(hostname -I | awk '{print $1}')
echo
echo "== Done =="
if [ ! -s "$DEST/sk-token" ] && ! grep -q '^AS_SK_TOKEN=.' "$DEST/anchorscreen.env"; then
  echo "NEXT: create the Signal K token (read/write user) - see README, 'Requirements'."
fi
echo "Local screen: opens by itself on the DSI while the anchor is down."
echo "Network:      http://$IP:$PORT/"
echo "Sound test:   the 'Testar som' button on the page"
echo "Logs:         journalctl -u anchorscreen -f"
