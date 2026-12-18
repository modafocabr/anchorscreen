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
  cp "$SRC"/static/*.html "$DEST/static/"   # index.html and kiosk.html (DSI frame page)
  cp "$SRC/uninstall.sh" "$DEST/" 2>/dev/null || true
fi
[ -f "$DEST/anchorscreen.env" ] || cp "$SRC/anchorscreen.env.example" "$DEST/anchorscreen.env" 2>/dev/null || touch "$DEST/anchorscreen.env"
chown -R "$RUN_USER": "$DEST" 2>/dev/null || true
chmod +x "$DEST/anchorscreen.py"
[ -f "$DEST/sk-token" ] && chmod 600 "$DEST/sk-token"
chmod 600 "$DEST/anchorscreen.env"   # may hold AS_SK_TOKEN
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
# while the anchor is down, and a minimum brightness while wind or anchor is on the DSI
MIN_PCT="${AS_SCREEN_MIN_PCT:-$(sed -n 's/^[[:space:]]*AS_SCREEN_MIN_PCT=//p' "$DEST/anchorscreen.env" 2>/dev/null | tail -1)}"
MIN_PCT=$(printf '%s' "$MIN_PCT" | tr -d '\r"'"'"' ')
MIN_PCT="${MIN_PCT:-25}"
case "$MIN_PCT" in *[!0-9]*) echo "WARNING: AS_SCREEN_MIN_PCT must be 0-100 - using 25"; MIN_PCT=25 ;; esac
[ "$MIN_PCT" -gt 100 ] && { echo "WARNING: AS_SCREEN_MIN_PCT above 100 - using 100"; MIN_PCT=100; }
if [ -f "$IDLE" ]; then
  TMP_IDLE="$IDLE.tmp-anchorscreen"
  as_user cp -p "$IDLE" "$TMP_IDLE"
  if RESULT=$(as_user python3 "$SRC/tools/patch_idle.py" "$TMP_IDLE" "$MIN_PCT"); then
    if [ "$RESULT" = unchanged ]; then
      echo "$IDLE already patched"
    elif bash -n "$TMP_IDLE"; then
      [ -f "$IDLE.bak-anchorscreen" ] || as_user cp -p "$IDLE" "$IDLE.bak-anchorscreen"
      as_user sh -c 'cat "$1" > "$2"' sh "$TMP_IDLE" "$IDLE"
      echo "patched $IDLE (backup: $IDLE.bak-anchorscreen)"
      # only the running script (started as "bash $IDLE" by the autostart), not an editor
      pkill -u "$RUN_USER" -f "bash $IDLE" || true
      # the old copy's children (sleep, curl) keep its flock for a few seconds: wait, or the new copy exits at once
      freed=0
      for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do as_user flock -n /tmp/screen-idle.lock true 2>/dev/null && { freed=1; break; }; sleep 0.5; done
      [ "$freed" = 1 ] || echo "WARNING: the old $IDLE is still running (started by another user?) - the change takes effect after a reboot"
      as_user setsid "$IDLE" >/dev/null 2>&1 < /dev/null &
      echo "$IDLE restarted"
    else
      echo "WARNING: $IDLE would have a syntax error after the change - left as it was"
    fi
  else
    echo "WARNING: could not patch $IDLE - add this line after the xprintidle line yourself:"
    echo "         [ -f /dev/shm/anchor_active ] && idle=0   $MARK"
  fi
  rm -f "$TMP_IDLE"
else
  echo "no $IDLE found - skipped (only needed if you use a custom backlight idle script)"
fi

sleep 2
IP=$(hostname -I | awk '{print $1}')
echo
echo "== Done =="
if [ ! -s "$DEST/sk-token" ] && ! grep -q '^AS_SK_TOKEN=.' "$DEST/anchorscreen.env"; then
  echo "NEXT: create the Signal K token (admin user) - see README, 'Requirements'."
fi
echo "Local screen: opens by itself on the DSI while the anchor is down."
echo "Network:      http://$IP:$PORT/"
echo "Sound test:   the 'Testar som' button on the page"
echo "Logs:         journalctl -u anchorscreen -f"
