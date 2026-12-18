#!/usr/bin/python3
"""Webcam S23 Ultra — panneau de contrôle pour utiliser un téléphone Android
(testé avec un Galaxy S23 Ultra) comme webcam du PC sous Linux, via scrcpy et
la webcam virtuelle v4l2loopback.

https://github.com/joachimageron/webcam-s23"""

import json
import os
import re
import signal
import stat
import subprocess
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

APP_ID = "fr.local.WebcamS23"
# Numéro de série du téléphone à utiliser (adb devices) ; vide = le premier trouvé.
SERIAL = os.environ.get("WEBCAM_S23_SERIAL", "")
V4L2_SINK = os.environ.get("WEBCAM_S23_DEVICE", "/dev/video0")   # webcam virtuelle v4l2loopback
CAM_NAME = "OBS Virtual Camera"   # nom de cette webcam dans les applis
MIC_SINK = "webcam_s23_sortie"
MIC_SOURCE = "webcam_s23_micro"
MIC_NAME = "Micro S23 Ultra"
SENSOR = {"back": 90, "front": 270}   # orientation des capteurs (dumpsys media.camera)

CONFIG_DIR = os.path.join(GLib.get_user_config_dir(), "webcam-s23")
CONFIG = os.path.join(CONFIG_DIR, "reglages.json")
LOG_DIR = os.path.join(GLib.get_user_cache_dir(), "webcam-s23")
LOG = os.path.join(LOG_DIR, "scrcpy.log")
RUNTIME_DIR = os.path.join(GLib.get_user_runtime_dir(), "webcam-s23")
FIFO = os.path.join(RUNTIME_DIR, "apercu.mkv")   # flux vidéo copié par scrcpy pour l'aperçu
# ffmpeg du système de préférence (celui de Homebrew peut manquer de décodeurs).
FFMPEG = "/usr/bin/ffmpeg" if os.path.exists("/usr/bin/ffmpeg") else "ffmpeg"
PREVIEW_LONG = 640    # taille (côté le plus long) de l'image d'aperçu

ENV = dict(os.environ)
ENV["PATH"] = "/home/linuxbrew/.linuxbrew/bin:" + ENV.get("PATH", "")
ENV["LC_ALL"] = "C"

CAMERAS = [("back", "Arrière"), ("front", "Avant (selfie)")]
# Valeur = rotation du téléphone, en degrés dans le sens horaire depuis la position debout.
ORIENTATIONS = [(90, "Paysage"), (0, "Portrait"),
                (270, "Paysage (retourné)"), (180, "Portrait (retourné)")]
QUALITIES = [("720", "720p (plus léger)", (1280, 720)),
             ("1080", "1080p (recommandé)", (1920, 1080)),
             ("1440", "1440p (plus net, plus lourd)", (2560, 1440))]
ZOOM_RANGE = {"back": (0.6, 10.0), "front": (1.0, 8.0)}

DEFAULTS = {
    "camera": "back", "orientation": 90, "mirror": False, "zoom": 1.0,
    "quality": "1080", "torch": False, "mic": False, "preview": True,
    "autostart": True,
}

HELP_TEXT = ("Branche-le en USB, ou active « Débogage sans fil » dans les Options "
             "pour les développeurs (téléphone sur le même Wi-Fi que le PC).")

CSS = """
.apercu { background-color: black; color: white; border-radius: 12px; }
.badge-direct { background-color: alpha(#e01b24, 0.9); color: white; border-radius: 6px;
                padding: 2px 8px; font-weight: bold; font-size: smaller; }
"""

MAX_FAILURES = 4       # échecs de démarrage d'affilée avant d'abandonner
RETRY_SECONDS = 5      # délai entre deux tentatives de reconnexion
POLL_SECONDS = 15      # rafraîchissement batterie / détection du téléphone


# --------------------------------------------------------------------------- outils

def run(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, env=ENV, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (subprocess.TimeoutExpired, OSError) as e:
        return -1, str(e)


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(CONFIG) as f:
            data = json.load(f)
        for k, v in data.items():
            if k in DEFAULTS and type(v) is type(DEFAULTS[k]) or (k == "zoom" and isinstance(v, (int, float))):
                s[k] = v
    except (OSError, ValueError):
        pass
    if s["camera"] not in dict(CAMERAS):
        s["camera"] = "back"
    if s["orientation"] not in dict(ORIENTATIONS):
        s["orientation"] = 90
    if s["quality"] not in [q[0] for q in QUALITIES]:
        s["quality"] = "1080"
    s["zoom"] = float(s["zoom"])
    return s


def save_settings(s):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(CONFIG, "w") as f:
            json.dump(s, f, indent=2)
    except OSError:
        pass


def is_wifi(addr):
    return ":" in addr or "._adb-tls-connect." in addr


def wanted(serial):
    return not SERIAL or serial == SERIAL


def find_device():
    """Retourne (lien, cible, message) : lien = "usb" / "wifi" / None."""
    run(["adb", "start-server"], timeout=15)
    _, out = run(["adb", "devices"])
    rows = [line.split() for line in out.splitlines()[1:] if len(line.split()) >= 2]

    for serial, state, *_ in rows:
        if is_wifi(serial) or not wanted(serial):
            continue
        if state == "device":
            return "usb", serial, None
        if state == "unauthorized":
            return None, None, "Déverrouille le téléphone et accepte la demande de débogage USB."

    for addr, state, *_ in rows:
        if not is_wifi(addr):
            continue
        if state == "device":
            _, sn = run(["adb", "-s", addr, "get-serialno"])
            if wanted(sn.strip()):
                return "wifi", addr, None
        elif ":" in addr:
            run(["adb", "disconnect", addr])

    _, out = run(["avahi-browse", "-rpt", "_adb-tls-connect._tcp"], timeout=8)
    for line in out.splitlines():
        f = line.split(";")
        if len(f) > 9 and f[0] == "=" and f[2] == "IPv4" and (not SERIAL or f"serial={SERIAL}" in line):
            addr = f"{f[7]}:{f[8]}"
            _, res = run(["adb", "connect", addr], timeout=10)
            if re.search(r"\bconnected to\b", res):
                return "wifi", addr, None
            return None, None, ("Le téléphone refuse ce PC : son autorisation de débogage a expiré "
                                "(Android l'efface après 7 jours sans connexion). Branche-le une fois "
                                "en USB et accepte « Toujours autoriser » : le Wi-Fi remarchera ensuite.")
    return None, None, None


def output_dims(s):
    """Taille (largeur, hauteur) de l'image envoyée à la webcam, et rotation à appliquer."""
    cam, r = s["camera"], s["orientation"]
    theta = (SENSOR[cam] - r) % 360 if cam == "back" else (SENSOR[cam] + r) % 360
    w, h = dict((k, size) for k, _, size in QUALITIES)[s["quality"]]
    return ((w, h) if theta in (0, 180) else (h, w)), theta


def battery_info(target):
    _, out = run(["adb", "-s", target, "shell", "dumpsys", "battery"], timeout=8)

    def val(key):
        m = re.search(rf"^\s*{key}: (\S+)\s*$", out, re.M)
        return m.group(1) if m else None

    level, temp, status = val("level"), val("temperature"), val("status")
    if level is None:
        return None
    return {"level": int(level),
            "temp": int(temp) / 10 if temp and temp.lstrip("-").isdigit() else None,
            "charging": status in ("2", "5")}


def explain_failure(log, camera):
    if any(k in log for k in ("system-wide limit", "Camera disconnected", "CameraAccessException",
                               "Camera capture failed")):
        msg = "La caméra du téléphone est prise par autre chose (appli Appareil photo, déverrouillage par visage…)."
        if camera == "front":
            msg += " Pour la caméra avant, désactive « Écran allumé pendant le visionnage » sur le téléphone."
        return msg
    if "unauthorized" in log:
        return "Accepte la demande de débogage sur le téléphone."
    if "v4l2" in log.lower() and ("Could not" in log or "Failed" in log):
        return "La webcam virtuelle du PC est indisponible."
    if "disconnected" in log.lower() or "Could not find" in log or "no devices" in log.lower():
        return "Connexion au téléphone perdue."
    return f"scrcpy s'est arrêté (détails dans {LOG})."


class VirtualMic:
    """Micro virtuel « Micro S23 Ultra » alimenté par le son de scrcpy."""

    def __init__(self):
        self.modules = []

    def remove_leftovers(self):
        _, out = run(["pactl", "list", "short", "modules"])
        for line in out.splitlines():
            if MIC_SINK in line or MIC_SOURCE in line:
                run(["pactl", "unload-module", line.split()[0]])

    def load(self):
        if self.modules:
            return True
        self.remove_leftovers()
        rc, out = run(["pactl", "load-module", "module-null-sink", f"sink_name={MIC_SINK}",
                       "sink_properties='device.description=\"S23 Ultra (interne, micro)\"'"])
        if rc != 0:
            return False
        self.modules.append(out.strip())
        rc, out = run(["pactl", "load-module", "module-remap-source", f"master={MIC_SINK}.monitor",
                       f"source_name={MIC_SOURCE}",
                       f"source_properties='device.description=\"{MIC_NAME}\"'"])
        if rc != 0:
            self.unload()
            return False
        self.modules.append(out.strip())
        return True

    def unload(self):
        for m in reversed(self.modules):
            run(["pactl", "unload-module", m])
        self.modules = []


class PreviewReader:
    """Décode la copie du flux vidéo que scrcpy écrit dans un tube nommé (FIFO).

    L'aperçu ne lit PAS la webcam virtuelle : sinon Discord ne pourrait plus l'ouvrir."""

    def __init__(self, on_frame):
        self.on_frame = on_frame
        self.proc = None

    @property
    def running(self):
        return self.proc is not None

    def start(self, w, h):
        self.stop()
        try:
            os.makedirs(RUNTIME_DIR, exist_ok=True)
            if os.path.lexists(FIFO) and not stat.S_ISFIFO(os.lstat(FIFO).st_mode):
                os.remove(FIFO)
            if not os.path.exists(FIFO):
                os.mkfifo(FIFO, 0o600)
        except OSError:
            return False
        # low_delay : décodage image par image (sans lui, ffmpeg garde ~15 images en réserve,
        # soit ~0,5 s de retard). Toutes les images sont gardées : sauter des images ajoute du retard.
        cmd = [FFMPEG, "-loglevel", "error", "-nostdin", "-probesize", "32768", "-analyzeduration", "0",
               "-flags", "low_delay", "-f", "matroska", "-i", FIFO, "-map", "0:v:0",
               "-vf", f"scale={w}:{h}:flags=bilinear,format=rgb24",
               "-fps_mode", "passthrough", "-flush_packets", "1", "-f", "rawvideo", "-"]
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            return False
        self.proc = p
        threading.Thread(target=self._read, args=(p, w, h), daemon=True).start()
        return True

    def _read(self, p, w, h):
        size = w * h * 3
        while True:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            if p is self.proc:
                self.on_frame(buf, w, h)

    def stop(self):
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()


# --------------------------------------------------------------------------- fenêtre

class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Webcam S23 Ultra")
        self.set_default_size(500, 960)
        self.s = load_settings()
        self.mic = VirtualMic()
        self.preview = PreviewReader(self.on_preview_frame)
        self.latest_frame = None
        self.frame_pending = False
        self.run_dims = None        # taille de l'image envoyée à la webcam (largeur, hauteur)

        self.proc = None            # processus scrcpy en cours
        self.want = False           # l'utilisateur veut la webcam allumée
        self.restart_pending = False
        self.launching = False
        self.polling = False
        self.streaming = False      # image confirmée dans la webcam virtuelle
        self.link = None            # "usb" / "wifi"
        self.target = None          # numéro de série ou ip:port
        self.battery = None
        self.error = None
        self.not_found_msg = None
        self.searched = False
        self.failures = 0
        self.started_at = 0.0
        self.run_settings = None
        self.good_settings = None   # derniers réglages dont l'image avait le bon format
        self.format_fix_tried = False
        self.warned = set()
        self.closing = False
        self._restart_src = 0
        self._retry_src = 0
        self._loading = True

        self.build_ui()
        self._loading = False
        self.update_sensitivity()
        self.refresh_status()

        self.mic.remove_leftovers()
        GLib.timeout_add_seconds(POLL_SECONDS, self.poll)
        if self.s["autostart"]:
            self.start()
        else:
            self.poll()
        self.connect("close-request", self.on_close)

    # ------------------------------------------------------------------ interface
    def build_ui(self):
        self.toasts = Adw.ToastOverlay()
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        page = Adw.PreferencesPage()

        css = Gtk.CssProvider()
        css.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True,
                                   hexpand=True, vexpand=True)
        self.placeholder = Adw.StatusPage(icon_name="camera-web-symbolic", title="Webcam arrêtée")
        self.placeholder.add_css_class("compact")
        self.preview_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.preview_stack.add_named(self.placeholder, "vide")
        self.preview_stack.add_named(self.picture, "image")
        overlay = Gtk.Overlay(child=self.preview_stack)
        self.live_badge = Gtk.Label(label="● EN DIRECT", halign=Gtk.Align.START, valign=Gtk.Align.START,
                                    margin_start=10, margin_top=10, visible=False)
        self.live_badge.add_css_class("badge-direct")
        overlay.add_overlay(self.live_badge)
        self.preview_area = Gtk.Box(margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)
        self.preview_area.add_css_class("apercu")
        self.preview_area.set_overflow(Gtk.Overflow.HIDDEN)
        self.preview_area.set_size_request(-1, 150)
        self.preview_area.append(overlay)

        paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, wide_handle=True,
                          start_child=self.preview_area, end_child=page,
                          resize_start_child=True, resize_end_child=True,
                          shrink_start_child=False, shrink_end_child=False)
        paned.set_position(330)
        view.set_content(paned)
        self.toasts.set_child(view)
        self.set_content(self.toasts)

        # État + bouton principal
        g = Adw.PreferencesGroup()
        self.status_row = Adw.ActionRow(use_markup=False)
        self.status_row.set_subtitle_lines(0)
        self.status_icon = Gtk.Image.new_from_icon_name("camera-web-symbolic")
        self.status_icon.set_pixel_size(28)
        self.status_row.add_prefix(self.status_icon)
        g.add(self.status_row)

        self.help_row = Adw.ActionRow(use_markup=False, title="Téléphone introuvable",
                                      subtitle=HELP_TEXT)
        self.help_row.set_subtitle_lines(0)
        retry = Gtk.Button(label="Réessayer", valign=Gtk.Align.CENTER)
        retry.connect("clicked", lambda *_: self.poll())
        self.help_row.add_suffix(retry)
        g.add(self.help_row)

        self.main_btn = Gtk.Button(halign=Gtk.Align.CENTER, margin_top=12)
        self.main_btn.add_css_class("pill")
        self.main_btn.set_size_request(240, -1)
        self.main_btn.connect("clicked", self.on_main_clicked)
        g.add(self.main_btn)
        page.add(g)

        # Image
        g = Adw.PreferencesGroup(title="Image")
        self.cam_row = self.combo(g, "Caméra", [c[1] for c in CAMERAS],
                                  [c[0] for c in CAMERAS].index(self.s["camera"]),
                                  lambda i: self.set_option("camera", CAMERAS[i][0]))
        self.orient_row = self.combo(g, "Orientation du téléphone", [o[1] for o in ORIENTATIONS],
                                     [o[0] for o in ORIENTATIONS].index(self.s["orientation"]),
                                     lambda i: self.set_option("orientation", ORIENTATIONS[i][0]),
                                     subtitle="Image à l'envers ? Choisis la version « retournée ». "
                                              "Coupe la caméra dans Discord avant de changer.")
        self.mirror_row = self.switch(g, "Effet miroir", "mirror", "Inverse la gauche et la droite")

        lo, hi = ZOOM_RANGE[self.s["camera"]]
        self.zoom_row = Adw.SpinRow.new_with_range(lo, hi, 0.1)
        self.zoom_row.set_title("Zoom")
        self.zoom_row.set_subtitle("0,6 = grand angle (caméra arrière)")
        self.zoom_row.set_digits(1)
        self.zoom_row.set_value(min(max(self.s["zoom"], lo), hi))
        self.zoom_row.connect("notify::value", lambda r, _p: self.set_option("zoom", round(r.get_value(), 1)))
        g.add(self.zoom_row)

        self.quality_row = self.combo(g, "Qualité", [q[1] for q in QUALITIES],
                                      [q[0] for q in QUALITIES].index(self.s["quality"]),
                                      lambda i: self.set_option("quality", QUALITIES[i][0]))
        self.torch_row = self.switch(g, "Lampe torche", "torch", "Caméra arrière uniquement")
        page.add(g)

        # Son
        g = Adw.PreferencesGroup(title="Son")
        self.switch(g, "Micro du téléphone", "mic",
                    f"Ajoute un micro « {MIC_NAME} » sur le PC (avec réduction d'écho et de bruit)")
        page.add(g)

        # Aperçu et démarrage
        g = Adw.PreferencesGroup(title="Aperçu et démarrage")
        self.preview_row = self.switch(
            g, "Aperçu de l'image", "preview",
            "En haut de cette fenêtre : fais glisser la séparation pour l'agrandir")
        self.switch(g, "Démarrer dès l'ouverture de l'appli", "autostart")
        page.add(g)

        # Aide
        g = Adw.PreferencesGroup(
            title="Dans Discord, Zoom, OBS, le navigateur…",
            description="Fermer cette fenêtre arrête la webcam et tout ce qu'elle a lancé.")
        for title, sub in (("Caméra à choisir", f"« {CAM_NAME} »"),
                           ("Micro à choisir (si activé)", f"« {MIC_NAME} »")):
            row = Adw.ActionRow(title=title, subtitle=sub, use_markup=False)
            g.add(row)
        page.add(g)

    def combo(self, group, title, labels, selected, on_change, subtitle=None):
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new(labels), use_markup=False)
        if subtitle:
            row.set_subtitle(subtitle)
        row.set_selected(selected)
        row.connect("notify::selected", lambda r, _p: on_change(r.get_selected()))
        group.add(row)
        return row

    def switch(self, group, title, key, subtitle=None):
        row = Adw.SwitchRow(title=title, use_markup=False)
        if subtitle:
            row.set_subtitle(subtitle)
        row.set_active(self.s[key])
        row.connect("notify::active", lambda r, _p: self.set_option(key, r.get_active()))
        group.add(row)
        return row

    def toast(self, text, timeout=4):
        t = Adw.Toast(title=GLib.markup_escape_text(text))
        t.set_timeout(timeout)
        self.toasts.add_toast(t)

    def update_sensitivity(self):
        back = self.s["camera"] == "back"
        self.torch_row.set_sensitive(back)
        lo, hi = ZOOM_RANGE[self.s["camera"]]
        adj = self.zoom_row.get_adjustment()
        adj.set_lower(lo)
        adj.set_upper(hi)
        if not lo <= self.zoom_row.get_value() <= hi:
            self.zoom_row.set_value(min(max(self.zoom_row.get_value(), lo), hi))
        self.preview_area.set_visible(self.s["preview"])

    def refresh_status(self):
        icon = self.status_icon
        for c in ("success", "warning", "error", "dim-label"):
            icon.remove_css_class(c)

        details = []
        if self.link:
            details.append("USB" if self.link == "usb" else "Wi-Fi")
        if self.battery:
            b = self.battery
            txt = f"Batterie {b['level']} %"
            if b["charging"]:
                txt += " (en charge)"
            if b["temp"] is not None:
                txt += f" · {b['temp']:.0f} °C"
            details.append(txt)

        if self.want and self.streaming:
            title, css = "Webcam en marche", "success"
            q = dict((k, v) for k, v, _ in QUALITIES)[self.run_settings["quality"]] if self.run_settings else ""
            details.insert(1 if self.link else 0, q.split(" ")[0])
        elif self.want and self.restart_pending:
            title, css = "Application des réglages…", "warning"
        elif self.want and self.failures:
            title, css = "Reconnexion…", "warning"
        elif self.want and not self.target and not self.launching and not self.proc:
            title, css = "En attente du téléphone…", "warning"
        elif self.want:
            title, css = "Démarrage…", "warning"
        else:
            title, css = "Webcam arrêtée", "dim-label"
            if self.error:
                css = "error"

        if details:
            subtitle = " · ".join(details)
        elif self.target is None:
            subtitle = "Téléphone introuvable" if self.searched and not self.launching else "Recherche du téléphone…"
        else:
            subtitle = ""
        if self.error and not self.streaming:
            subtitle = self.error + ("\n" + subtitle if subtitle else "")
        self.status_row.set_title(title)
        self.status_row.set_subtitle(subtitle)
        icon.add_css_class(css)
        self.help_row.set_visible(self.searched and self.target is None and not self.launching)
        self.help_row.set_title("Action nécessaire sur le téléphone" if self.not_found_msg
                                else "Téléphone introuvable")
        self.help_row.set_subtitle(self.not_found_msg or HELP_TEXT)

        if not self.want:
            self.placeholder.set_title("Webcam arrêtée")
            self.placeholder.set_description("Clique sur « Démarrer la webcam »")
        elif self.streaming:
            self.placeholder.set_title("Chargement de l'aperçu…")
            self.placeholder.set_description(None)
        else:
            self.placeholder.set_title(title)
            self.placeholder.set_description(None)
        self.live_badge.set_visible(self.want and self.streaming)

        if self.want:
            self.main_btn.set_label("Arrêter la webcam")
            self.main_btn.remove_css_class("suggested-action")
            self.main_btn.add_css_class("destructive-action")
        else:
            self.main_btn.set_label("Démarrer la webcam")
            self.main_btn.remove_css_class("destructive-action")
            self.main_btn.add_css_class("suggested-action")

    # ------------------------------------------------------------------ réglages
    def set_option(self, key, value):
        if self._loading or self.s.get(key) == value:
            return
        self.s[key] = value
        self.format_fix_tried = False
        save_settings(self.s)
        self.update_sensitivity()
        if key == "autostart" or not self.want:
            return
        if self._restart_src:
            GLib.source_remove(self._restart_src)
        self._restart_src = GLib.timeout_add(800, self.apply_settings)

    def apply_settings(self):
        self._restart_src = 0
        if self.proc and self.run_settings != self.s:
            self.restart_pending = True
            self.refresh_status()
            self.terminate()
        return False

    # ------------------------------------------------------------------ marche / arrêt
    def on_main_clicked(self, _btn):
        if self.want:
            self.stop()
        else:
            self.start()

    def start(self):
        self.want = True
        self.failures = 0
        self.error = None
        self.refresh_status()
        self.launch()

    def stop(self):
        self.want = False
        self.restart_pending = False
        if self._retry_src:
            GLib.source_remove(self._retry_src)
            self._retry_src = 0
        if self.proc:
            self.terminate()
        else:
            self.clear_preview()
            self.mic.unload()
        self.streaming = False
        self.refresh_status()

    def terminate(self):
        p = self.proc
        if p and p.poll() is None:
            p.terminate()
            GLib.timeout_add_seconds(4, lambda: (p.poll() is None and p.kill()) and False)

    def launch(self):
        self._retry_src = 0
        if not self.want or self.proc or self.launching:
            return False
        self.launching = True
        self.refresh_status()
        threading.Thread(target=lambda: GLib.idle_add(self.on_found, *find_device()), daemon=True).start()
        return False

    def on_found(self, link, target, msg):
        self.launching = False
        self.searched = True
        self.link, self.target = link, target
        self.not_found_msg = msg
        if not self.want or self.closing:
            self.refresh_status()
            return False
        if not target:
            self.battery = None
            self.refresh_status()
            self._retry_src = GLib.timeout_add_seconds(RETRY_SECONDS, self.launch)
            return False
        self.spawn()
        self.poll()
        return False

    def build_command(self):
        s = self.s
        cam = s["camera"]
        self.run_dims, theta = output_dims(s)
        orient = f"flip{(-theta) % 360}" if s["mirror"] else str(theta)
        w, h = dict((k, size) for k, _, size in QUALITIES)[s["quality"]]
        cmd = ["scrcpy", f"--serial={self.target}", "--video-source=camera",
               f"--camera-facing={cam}", f"--camera-size={w}x{h}", "--camera-fps=30",
               f"--capture-orientation={orient}", f"--v4l2-sink={V4L2_SINK}"]
        lo, hi = ZOOM_RANGE[cam]
        zoom = min(max(s["zoom"], lo), hi)
        if abs(zoom - 1.0) > 0.01:
            cmd.append(f"--camera-zoom={zoom:.1f}")
        if cam == "back" and s["torch"]:
            cmd.append("--camera-torch")

        env = dict(ENV)
        if s["mic"] and self.mic.load():
            cmd.append("--audio-source=mic-voice-communication")
            # Envoie le son du téléphone dans la sortie virtuelle (jamais dans le casque).
            env.update(SDL_AUDIO_DRIVER="pipewire",
                       PIPEWIRE_PROPS="{ target.object = %s node.dont-fallback = true "
                                      "node.dont-reconnect = true }" % MIC_SINK)
        else:
            if s["mic"]:
                self.toast("Impossible de créer le micro virtuel")
            self.mic.unload()
            cmd.append("--no-audio")

        cmd.append("--no-window")
        if s["preview"]:
            # scrcpy recopie le flux vidéo dans un tube nommé, décodé pour l'aperçu.
            cmd += [f"--record={FIFO}", "--record-format=mkv"]
        return cmd, env

    def preview_size(self):
        w, h = self.run_dims
        k = PREVIEW_LONG / max(w, h)
        return max(2, round(w * k / 2) * 2), max(2, round(h * k / 2) * 2)

    def spawn(self):
        cmd, env = self.build_command()
        self.clear_preview()
        if self.s["preview"] and not self.preview.start(*self.preview_size()):
            cmd = [c for c in cmd if not c.startswith("--record")]
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(LOG, "w") as logf:
            logf.write("$ " + " ".join(cmd) + "\n")
            logf.flush()
            # stdbuf : journal écrit ligne par ligne (sinon scrcpy garde ses messages en mémoire).
            self.proc = subprocess.Popen(["stdbuf", "-oL", "-eL"] + cmd, env=env, stdin=subprocess.DEVNULL, stdout=logf,
                                         stderr=subprocess.STDOUT, start_new_session=True)
        self.run_settings = dict(self.s)
        self.started_at = time.monotonic()
        self.streaming = False
        p = self.proc
        threading.Thread(target=lambda: GLib.idle_add(self.on_exit, p, p.wait()), daemon=True).start()
        GLib.timeout_add(500, self.check_streaming, p)
        self.refresh_status()

    def check_streaming(self, p):
        if p is not self.proc:
            return False
        try:
            with open(LOG, errors="replace") as f:
                started = "v4l2 sink started" in f.read()
        except OSError:
            started = False
        if not started:
            _, info = run(["v4l2-ctl", "-d", V4L2_SINK, "--info"], timeout=3)
            started = "Video Capture" in info and p.poll() is None
        if started:
            self.streaming = True
            self.error = None
            self.refresh_status()
            GLib.timeout_add(1500, self.check_format, p)
            return False
        return time.monotonic() - self.started_at < 30

    def check_format(self, p):
        """Une appli qui lit la webcam (Discord, navigateur…) en bloque la taille d'image. Si
        l'orientation ou la qualité change pendant ce temps, l'image arriverait cassée : on revient
        alors aux réglages qui donnent la taille bloquée, et on prévient."""
        if p is not self.proc or not self.run_dims:
            return False
        _, fmt = run(["v4l2-ctl", "-d", V4L2_SINK, "--get-fmt-video"], timeout=3)
        m = re.search(r"Width/Height\s*:\s*(\d+)/(\d+)", fmt)
        if not m:
            return False
        locked = (int(m.group(1)), int(m.group(2)))
        if locked == tuple(self.run_dims):
            self.good_settings = dict(self.run_settings)
            self.format_fix_tried = False
            return False

        fix = None if self.format_fix_tried else self.settings_for_dims(locked)
        if fix is None:
            self.toast("Une appli (Discord, navigateur…) bloque le format de la webcam : coupe "
                       "puis rallume la caméra dans cette appli.", 15)
            return False
        self.format_fix_tried = True
        what = [name for key, name in (("orientation", "l'orientation"), ("quality", "la qualité"))
                if fix[key] != self.s[key]]
        self._loading = True
        self.s.update(fix)
        self.orient_row.set_selected([o[0] for o in ORIENTATIONS].index(fix["orientation"]))
        self.quality_row.set_selected([q[0] for q in QUALITIES].index(fix["quality"]))
        self._loading = False
        save_settings(self.s)
        self.toast(f"Une appli (Discord, navigateur…) utilise la webcam : impossible de changer "
                   f"{' et '.join(what) or 'le format'} pendant ce temps, réglage remis comme avant. "
                   f"Coupe d'abord la caméra dans cette appli.", 15)
        self.restart_pending = True
        self.refresh_status()
        self.terminate()
        return False

    def settings_for_dims(self, dims):
        """Orientation et qualité, au plus près des réglages actuels, qui donnent cette taille d'image."""
        cands = []
        if self.good_settings:
            cands.append(self.good_settings)
        quals = [self.s["quality"]] + [k for k, _, _ in QUALITIES if k != self.s["quality"]]
        cands += [{"quality": q, "orientation": o} for q in quals for o, _ in ORIENTATIONS]
        for c in cands:
            fix = {"orientation": c["orientation"], "quality": c["quality"]}
            if output_dims(dict(self.s, **fix))[0] == tuple(dims):
                return fix
        return None

    # ------------------------------------------------------------------ aperçu
    def on_preview_frame(self, buf, w, h):      # appelé depuis le fil de lecture
        self.latest_frame = (buf, w, h)
        if not self.frame_pending:
            self.frame_pending = True
            GLib.idle_add(self.show_frame)

    def show_frame(self):
        self.frame_pending = False
        frame = self.latest_frame
        if frame is None or not self.preview.running:
            return False
        buf, w, h = frame
        tex = Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(buf), w * 3)
        self.picture.set_paintable(tex)
        if self.preview_stack.get_visible_child_name() != "image":
            self.preview_stack.set_visible_child_name("image")
        return False

    def clear_preview(self):
        self.preview.stop()
        self.latest_frame = None
        self.picture.set_paintable(None)
        self.preview_stack.set_visible_child_name("vide")

    def on_exit(self, p, rc):
        if p is not self.proc:
            return False
        self.proc = None
        self.streaming = False
        self.clear_preview()
        ran = time.monotonic() - self.started_at
        if self.closing:
            return False
        if not self.want:
            self.mic.unload()
            self.refresh_status()
            return False
        if self.restart_pending:
            self.restart_pending = False
            self.launch()
            return False

        try:
            with open(LOG, errors="replace") as f:
                log = f.read()[-6000:]
        except OSError:
            log = ""
        reason = explain_failure(log, self.run_settings["camera"] if self.run_settings else "back")
        self.failures = 1 if ran > 20 else self.failures + 1
        if self.failures > MAX_FAILURES:
            self.want = False
            self.failures = 0
            self.error = reason
            self.mic.unload()
            self.toast("Webcam arrêtée : " + reason, timeout=8)
            self.refresh_status()
            return False
        self.error = reason
        self.refresh_status()
        self._retry_src = GLib.timeout_add_seconds(2 if ran > 20 else RETRY_SECONDS, self.launch)
        return False

    # ------------------------------------------------------------------ surveillance
    def poll(self):
        if self.polling or self.closing:
            return True
        self.polling = True

        def work():
            link, target, msg = self.link, self.target, self.not_found_msg
            if not (self.proc or self.launching):
                link, target, msg = find_device()
            bat = battery_info(target) if target else None
            GLib.idle_add(self.on_polled, link, target, msg, bat)

        threading.Thread(target=work, daemon=True).start()
        return True

    def on_polled(self, link, target, msg, bat):
        self.polling = False
        if not (self.proc or self.launching):
            self.searched = True
            self.link, self.target, self.not_found_msg = link, target, msg
        self.battery = bat
        if bat:
            if bat["temp"] and bat["temp"] >= 42 and "chaud" not in self.warned:
                self.warned.add("chaud")
                self.toast(f"Le téléphone chauffe ({bat['temp']:.0f} °C) : baisse la qualité ou retire sa coque", 8)
            if bat["level"] <= 15 and not bat["charging"] and "batterie" not in self.warned:
                self.warned.add("batterie")
                self.toast(f"Batterie du téléphone faible ({bat['level']} %) : branche-le", 8)
            if bat["charging"]:
                self.warned.discard("batterie")
        self.refresh_status()
        return False

    # ------------------------------------------------------------------ fermeture
    def on_close(self, *_):
        self.shutdown()
        return False

    def shutdown(self):
        if self.closing:
            return
        self.closing = True
        self.want = False
        p = self.proc
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=4)
            except subprocess.TimeoutExpired:
                p.kill()
        self.proc = None
        self.preview.stop()
        self.mic.unload()
        run(["adb", "kill-server"])


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)
        self.win = None

    def do_activate(self):
        if not self.win:
            self.win = Window(self)
        self.win.present()

    def do_shutdown(self):
        if self.win:
            self.win.shutdown()
        Adw.Application.do_shutdown(self)


def main():
    app = App()

    def on_signal():
        if app.win:
            app.win.close()
        app.quit()
        return GLib.SOURCE_REMOVE

    try:
        gi.require_version("GLibUnix", "2.0")
        from gi.repository import GLibUnix
        signal_add = GLibUnix.signal_add
    except (ImportError, ValueError):
        signal_add = GLib.unix_signal_add
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal_add(GLib.PRIORITY_DEFAULT, sig, on_signal)
    return app.run(None)


if __name__ == "__main__":
    raise SystemExit(main())
