# Webcam S23 Ultra

Utilise ton téléphone Android comme **webcam (et micro) du PC sous Linux**, en USB ou en Wi‑Fi, avec une petite fenêtre de contrôle GTK 4 / libadwaita.

L'image du téléphone est envoyée dans une webcam virtuelle (`v4l2loopback`), que Discord, Zoom, OBS ou le navigateur voient comme une vraie webcam. Le transport vidéo repose sur [scrcpy](https://github.com/Genymobile/scrcpy).

<p align="center"><img src="docs/capture.png" alt="La fenêtre Webcam S23 Ultra" width="380"></p>

Testé avec un **Galaxy S23 Ultra** (Android 17), **scrcpy 5.0.1**, sur **Bazzite 45 (GNOME)**. Ça devrait fonctionner avec la plupart des téléphones Android 12+ (voir [Autres téléphones](#autres-téléphones)).

## Fonctionnalités

- **Bouton Démarrer / Arrêter**, avec l'état de la connexion (USB ou Wi‑Fi), la batterie et la température du téléphone.
- **Aperçu intégré** en haut de la fenêtre (30 images/s). Fais glisser la séparation pour l'agrandir.
- **USB ou Wi‑Fi automatiquement** : l'USB est utilisé si le téléphone est branché, sinon l'appli le trouve sur le réseau grâce au *débogage sans fil*.
- **Caméra** arrière ou avant, **orientation** (paysage / portrait / retournés), **effet miroir**, **zoom** (0,6 = grand angle), **qualité** (720p / 1080p / 1440p), **lampe torche**.
- **Micro du téléphone** (option) : ajoute un micro « Micro S23 Ultra » sur le PC, avec la réduction d'écho et de bruit du téléphone.
- **Les réglages s'appliquent à chaud** : la webcam redémarre en ~2 secondes.
- **Reconnexion automatique** si la connexion est perdue, avec un message clair en cas de vrai problème (caméra prise par une autre appli, etc.).
- **Alertes** batterie faible et téléphone trop chaud.
- **Rien ne reste en arrière-plan** : fermer la fenêtre arrête scrcpy, adb, l'aperçu et le micro virtuel.
- Réglages mémorisés, démarrage automatique de la webcam à l'ouverture (désactivable).

## Prérequis

| Quoi | Paquet / commande | Remarque |
|---|---|---|
| scrcpy ≥ 3 | `brew install scrcpy` | Homebrew (déjà présent sur Bazzite), ou paquet de la distribution |
| adb | `brew install --cask android-platform-tools` ou paquet `android-tools` | |
| Webcam virtuelle | module `v4l2loopback` avec `exclusive_caps=1` | Déjà fourni par Bazzite (« OBS Virtual Camera » sur `/dev/video0`) |
| ffmpeg, v4l2-ctl | paquets `ffmpeg`, `v4l-utils` | |
| avahi-browse | paquet `avahi-tools` | Pour trouver le téléphone en Wi‑Fi |
| pactl | `pulseaudio-utils` (marche avec PipeWire) | Pour le micro virtuel |
| Python + GTK | `python3-gobject`, `gtk4`, `libadwaita` | Déjà présents sur GNOME |

Si tu n'as pas encore de webcam virtuelle (hors Bazzite) :

```bash
sudo modprobe v4l2loopback devices=1 video_nr=0 exclusive_caps=1 card_label="OBS Virtual Camera"
```

Sur le téléphone : active les **Options pour les développeurs** (Paramètres → À propos du téléphone → Informations sur le logiciel → touche 7 fois « Numéro de version »), puis le **Débogage USB**.

## Installation

```bash
git clone https://github.com/joachimageron/webcam-s23.git
cd webcam-s23
./install.sh
```

Le script installe l'appli dans `~/.local/share/webcam-s23`, la commande `webcam-s23` dans `~/.local/bin`, et l'entrée « Webcam S23 Ultra » dans le menu des applications. Il signale les dépendances manquantes.

Pour mettre à jour : `git pull && ./install.sh`. Pour désinstaller : `./install.sh --desinstaller`.

## Utilisation

1. Branche le téléphone en USB (la première fois, accepte « Autoriser le débogage USB » sur le téléphone).
2. Lance **Webcam S23 Ultra** depuis le menu des applications.
3. Dans Discord / Zoom / OBS / le navigateur, choisis la caméra **« OBS Virtual Camera »** (et le micro **« Micro S23 Ultra »** si tu l'as activé).

> **Lance la webcam avant de tester la caméra dans Discord** : la webcam virtuelle n'apparaît comme caméra que lorsqu'une image y est envoyée.

### Sans câble (Wi‑Fi)

Sur le téléphone : **Options pour les développeurs → Débogage sans fil** (même réseau Wi‑Fi que le PC). L'appli trouve alors le téléphone toute seule quand il n'est pas branché.

- Si la connexion est refusée, associe le PC une fois : sur le téléphone, *Débogage sans fil → Associer l'appareil avec un code d'association*, puis sur le PC `adb pair IP:PORT` et tape le code.
- Le débogage sans fil peut se désactiver après un redémarrage du téléphone ou un changement de réseau. Pour le réactiver vite, ajoute la tuile : *Options pour les développeurs → Tuiles de développement pour la configuration rapide → Débogage sans fil*.

## Comment ça marche

```
Téléphone (caméra → encodeur H.264)
   │  scrcpy (USB ou Wi‑Fi)
   ▼
scrcpy sur le PC ──► /dev/video0 (v4l2loopback) ──► Discord, Zoom, OBS…
   │
   ├─► copie du flux (tube nommé, Matroska) ──► ffmpeg ──► aperçu dans la fenêtre
   └─► son du micro ──► sortie virtuelle PipeWire ──► source « Micro S23 Ultra »
```

- **L'aperçu ne lit pas la webcam virtuelle** : `v4l2loopback` n'accepte qu'un lecteur à la fois, Discord ne pourrait donc plus l'ouvrir. scrcpy écrit une copie du flux dans un tube nommé (`$XDG_RUNTIME_DIR/webcam-s23/apercu.mkv`), décodée par ffmpeg en mode faible latence.
- **Latence de l'aperçu** : environ 70 ms de plus que l'image envoyée à Discord (mesuré). Sans l'option `-flags low_delay` de ffmpeg, c'était ~530 ms.
- **Micro** : le son de scrcpy est dirigé vers une sortie virtuelle (`module-null-sink`) grâce à `PIPEWIRE_PROPS` (il ne peut jamais partir dans le casque), et une source virtuelle (`module-remap-source`) l'expose comme micro. Les deux modules sont retirés à l'arrêt.
- **Orientation** : calculée à partir de l'orientation des capteurs (`dumpsys media.camera` : 90° à l'arrière, 270° à l'avant) et appliquée sur le téléphone (`--capture-orientation`).

## Dépannage

| Problème | Solution |
|---|---|
| Le test caméra est grisé dans Discord | Démarre d'abord la webcam dans l'appli, puis rouvre les paramètres vidéo de Discord (ou redémarre Discord). |
| Image noire | La caméra arrière est sans doute contre la table. |
| « Téléphone introuvable » | Branche-le en USB, ou active le *Débogage sans fil* (même Wi‑Fi). Bouton « Réessayer ». |
| « Le téléphone refuse ce PC » | Android efface l'autorisation d'un PC après 7 jours sans connexion. Branche le téléphone une fois en USB et accepte *Toujours autoriser*. Pour éviter que ça revienne : *Options pour les développeurs → désactiver l'expiration des autorisations ADB* (ou `adb shell settings put global adb_allowed_connection_time 0`). |
| « La caméra est prise par autre chose » | Une appli du téléphone utilise la caméra (Appareil photo, déverrouillage par visage…). Avec la caméra avant, désactive *Paramètres → Fonctions avancées → Mouvements et gestes → Écran allumé pendant le visionnage*. |
| Image cassée ou écran noir après un changement d'orientation ou de qualité | Une appli qui utilise la webcam (Discord, navigateur…) bloque la taille de l'image. L'appli s'en rend compte, remet l'ancien réglage et prévient. Coupe d'abord la caméra dans cette appli, change le réglage, puis rallume-la. |
| Image à l'envers | Choisis la version « retournée » de l'orientation. |

Journal de scrcpy : `~/.cache/webcam-s23/scrcpy.log` · Réglages : `~/.config/webcam-s23/reglages.json`.

## Autres téléphones

L'appli n'utilise que des fonctions standard de scrcpy (`--video-source=camera`, Android 12 ou plus). Quelques valeurs en tête de `webcam_s23.py` sont calibrées pour le S23 Ultra : la plage de zoom (`ZOOM_RANGE`) et l'orientation des capteurs (`SENSOR`, standard sur la plupart des téléphones).

Variables d'environnement utiles :

- `WEBCAM_S23_SERIAL` : numéro de série (`adb devices`) du téléphone à utiliser si plusieurs sont connectés. Par défaut, le premier trouvé.
- `WEBCAM_S23_DEVICE` : webcam virtuelle à utiliser (par défaut `/dev/video0`).

## Licence

[MIT](LICENSE). scrcpy, utilisé par cette appli, est un projet séparé sous licence Apache 2.0.
