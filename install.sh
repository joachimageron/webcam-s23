#!/usr/bin/env bash
# Installe Webcam S23 Ultra pour l'utilisateur courant (aucun droit administrateur requis).
#
#   ./install.sh                 installe ou met à jour
#   ./install.sh --desinstaller  désinstalle (les réglages sont conservés)

set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SHARE="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$SHARE/webcam-s23"
BIN="$HOME/.local/bin/webcam-s23"
DESKTOP="$SHARE/applications/fr.local.WebcamS23.desktop"

if [[ ${1:-} == --desinstaller || ${1:-} == --uninstall ]]; then
  rm -rf "$APP_DIR" "$BIN" "$DESKTOP"
  update-desktop-database "$SHARE/applications" 2>/dev/null || true
  echo "Webcam S23 Ultra est désinstallée (réglages conservés dans ~/.config/webcam-s23)."
  exit 0
fi

# --- Vérification des dépendances (on installe quand même, mais on prévient)
export PATH="/home/linuxbrew/.linuxbrew/bin:$PATH"
missing=()
for cmd in scrcpy adb ffmpeg v4l2-ctl avahi-browse pactl stdbuf; do
  command -v "$cmd" >/dev/null || missing+=("$cmd")
done
/usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")' \
  2>/dev/null || missing+=("python3-gobject (GTK 4 + libadwaita)")
if ((${#missing[@]})); then
  echo "⚠ Il manque : ${missing[*]}" >&2
  echo "  Voir la section « Prérequis » du README." >&2
fi
if [[ ! -e ${WEBCAM_S23_DEVICE:-/dev/video0} ]]; then
  echo "⚠ Pas de webcam virtuelle ${WEBCAM_S23_DEVICE:-/dev/video0} : le module v4l2loopback est-il chargé ?" >&2
fi

# --- Installation
install -Dm755 "$SRC/webcam_s23.py" "$APP_DIR/webcam_s23.py"
install -Dm755 "$SRC/webcam-s23" "$BIN"
mkdir -p "$(dirname "$DESKTOP")"
cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=Webcam S23 Ultra
GenericName=Webcam
Comment=Utiliser le téléphone comme webcam, en USB ou en Wi-Fi
Exec=/usr/bin/python3 $APP_DIR/webcam_s23.py
Icon=camera-web
Terminal=false
StartupNotify=true
Categories=AudioVideo;Video;
Keywords=webcam;camera;samsung;telephone;scrcpy;micro;
EOF
update-desktop-database "$SHARE/applications" 2>/dev/null || true

echo "✔ Webcam S23 Ultra est installée : cherche « Webcam S23 Ultra » dans tes applications,"
echo "  ou lance « webcam-s23 » dans un terminal."
