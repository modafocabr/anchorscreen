#!/bin/bash
# Removes the service. Settings, token and saved state are kept.
# Remove o servico. Configuracao, token e estado salvo ficam.
RUN_USER="${SUDO_USER:-${USER:-$(id -un)}}"
HOME_DIR="$(getent passwd "$RUN_USER" | cut -d: -f6)"
DEST="${AS_DEST:-$HOME_DIR/anchorscreen}"
IDLE="${AS_IDLE_SCRIPT:-$HOME_DIR/screen-idle.sh}"
MARK="# anchorscreen: ancora no fundo, nao apaga"

as_user() {
  if [ "$(id -u)" = 0 ] && [ "$RUN_USER" != root ]; then sudo -u "$RUN_USER" -H "$@"; else "$@"; fi
}

sudo systemctl disable --now anchorscreen.service 2>/dev/null
sudo rm -f /etc/systemd/system/anchorscreen.service
sudo systemctl daemon-reload
rm -f /dev/shm/anchor_active /dev/shm/anchor_alarm /dev/shm/anchor_screen
rm -rf "$HOME_DIR/.anchorscreen-chromium"   # kiosk Chromium profile
# remove only the line install.sh added to the backlight script
if grep -qF "$MARK" "$IDLE" 2>/dev/null; then
  as_user sed -i "\\|$MARK|d" "$IDLE"
  pkill -u "$RUN_USER" -f "bash $IDLE"; sleep 1
  as_user setsid "$IDLE" >/dev/null 2>&1 < /dev/null &
fi
echo "removed (settings, token and state kept in $DEST)"
