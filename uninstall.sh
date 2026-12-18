#!/bin/bash
# Removes the service. Settings, token and saved state are kept.
# Remove o servico. Configuracao, token e estado salvo ficam.
RUN_USER="${SUDO_USER:-${USER:-$(id -un)}}"
HOME_DIR="$(getent passwd "$RUN_USER" | cut -d: -f6)"
DEST="${AS_DEST:-$HOME_DIR/anchorscreen}"
IDLE="${AS_IDLE_SCRIPT:-$HOME_DIR/screen-idle.sh}"
MARK="# anchorscreen: ancora no fundo, nao apaga"
MARK_BRIGHT="# anchorscreen: vento ou ancora na DSI, brilho minimo"

as_user() {
  if [ "$(id -u)" = 0 ] && [ "$RUN_USER" != root ]; then sudo -u "$RUN_USER" -H "$@"; else "$@"; fi
}

sudo systemctl disable --now anchorscreen.service 2>/dev/null
sudo rm -f /etc/systemd/system/anchorscreen.service
sudo systemctl daemon-reload
rm -f /dev/shm/anchor_active /dev/shm/anchor_alarm /dev/shm/anchor_screen
rm -rf "$HOME_DIR/.anchorscreen-chromium"   # kiosk Chromium profile
# remove only the lines install.sh added to the backlight script
if grep -qF -e "$MARK" -e "$MARK_BRIGHT" "$IDLE" 2>/dev/null; then
  as_user sed -i -e "\\|$MARK|d" -e "\\|$MARK_BRIGHT|d" "$IDLE"
  pkill -u "$RUN_USER" -f "bash $IDLE"
  # the old copy's children (sleep, curl) keep its flock for a few seconds: wait, or the new copy exits at once
  freed=0
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do as_user flock -n /tmp/screen-idle.lock true 2>/dev/null && { freed=1; break; }; sleep 0.5; done
  [ "$freed" = 1 ] || echo "WARNING: the old $IDLE is still running (started by another user?) - the change takes effect after a reboot"
  as_user setsid "$IDLE" >/dev/null 2>&1 < /dev/null &
fi
echo "removed (settings, token and state kept in $DEST)"
