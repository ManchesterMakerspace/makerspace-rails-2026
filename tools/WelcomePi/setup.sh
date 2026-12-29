#!/usr/bin/env bash
# Run on the Pi. See setup-pi0.MD for the wiring and first boot.
set -euo pipefail

usage() {
    echo "Usage: sudo bash setup.sh install | check | watch-door | enable-updates"
    echo "       sudo bash setup.sh desktop-blanking off|on"
    echo "  install     Configure a Pi Zero W, Pi 4 Model B or Pi 5 and install the service files"
    echo "  check       Report HDMI status and check the reader, database reads and broker subscriptions"
    echo "  watch-door  Wait for a fresh door check-in beside the running kiosk"
    echo "  enable-updates  Enroll this installation for automatic updates from master"
    echo "  desktop-blanking  Set the Raspberry Pi OS desktop's idle blanking policy"
}
die() { echo "$*" >&2; exit 1; }
if [[ $# == 1 && $1 == --help ]]; then usage; exit 0; fi
case "${1:-}" in
    desktop-blanking) [[ $# == 2 && ( $2 == off || $2 == on ) ]] || { usage >&2; exit 2; } ;;
    install|check|watch-door|enable-updates) [[ $# == 1 ]] || { usage >&2; exit 2; } ;;
    *) usage >&2; exit 2 ;;
esac
[[ $EUID == 0 ]] || die "Run this command with sudo on the Pi."
umask 022

app=/opt/welcomepi
case "$1" in
    desktop-blanking)
        # raspi-config selects the backend from the running compositor. On Lite
        # there is no desktop to configure; install already sets consoleblank=0.
        pgrep -x 'Xorg|labwc|wayfire' >/dev/null || die "Run from the Raspberry Pi OS desktop login while its session is active."
        blanking=1  # raspi-config uses 1 for disabled, 0 for enabled.
        if [[ $2 == on ]]; then blanking=0; fi
        raspi-config nonint do_blanking "$blanking"
        [[ $(raspi-config nonint get_blanking) == "$blanking" ]] || die "Could not verify the desktop blanking setting."
        echo "Desktop blanking set to $2. Log out and back in to apply it."
        exit 0
        ;;
    check|watch-door)
        if [[ -L "$app/current" ]]; then app="$app/current"; fi
        [[ -x "$app/.venv/bin/python" && -f /etc/welcomepi.env ]] || die "Run the install step first."
        args=("$1")
        if [[ $1 == check ]] && systemctl is-active --quiet welcomepi.service; then
            args+=(--reader-in-use)
        fi
        # Let systemd parse the credentials just as it does for the kiosk.
        exec systemd-run --quiet --wait --pipe --collect \
            -p User=welcomepi -p Group=welcomepi -p 'SupplementaryGroups=video dialout i2c' \
            -p EnvironmentFile=/etc/welcomepi.env -p WorkingDirectory="$app" -p LimitCORE=0 \
            "$app/.venv/bin/python" -B -u -m pi0.check "${args[@]}"
        ;;
esac

source_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
[[ -r "$source_dir/welcomepi/__main__.py" ]] || die "The WelcomePi source directory is incomplete."
board=$(/usr/bin/python3 -I "$source_dir/pi0/configure_boot.py" --check-platform)
if findmnt --noheadings --output FSTYPE --types overlay --mountpoint / >/dev/null; then
    echo "The root overlay is active. Changes to installed files and enrollment will disappear at reboot." >&2
    echo "For a permanent installation, disable the overlay in raspi-config and reboot before setup." >&2
fi

exec 9>/run/lock/welcomepi-setup.lock
flock 9
if getent passwd welcomepi >/dev/null; then
    case "$(getent passwd welcomepi | cut -d: -f7)" in
        */nologin|*/false) ;;
        *) die "welcomepi is an interactive login. Reserve that name for the kiosk service account." ;;
    esac
fi

install_updater() {
    local helper=/usr/local/lib/welcomepi-update
    if ! id -u welcomepi-build >/dev/null 2>&1; then
        useradd --system --user-group --no-create-home --home-dir /nonexistent \
            --shell /usr/sbin/nologin welcomepi-build
    fi
    [[ $(id -u welcomepi-build) != 0 && $(id -g welcomepi-build) != 0 ]] || \
        die "The dependency builder needs an unprivileged account."
    case "$(getent passwd welcomepi-build | cut -d: -f7)" in
        */nologin|*/false) ;;
        *) die "Reserve welcomepi-build for the non-interactive dependency builder." ;;
    esac
    install -d -m 0755 "$helper" /etc/systemd/system/welcomepi.service.d
    install -m 0644 "$source_dir"/deploy/{update,release}.py "$helper/"
    /usr/bin/python3 -E -s -B "$helper/update.py" enroll
    if systemctl is-active --quiet welcomepi.service; then
        # Enrollment or host maintenance can happen after this boot's first launch.
        install -d -m 0755 /run/welcomepi-update
        touch /run/welcomepi-update/boot-attempt
    fi
    install -m 0644 "$source_dir/deploy/current.conf" /etc/systemd/system/welcomepi.service.d/10-current.conf
    install -m 0644 "$source_dir"/deploy/welcomepi-update{.service,.timer,-boot.service,-verify.service} /etc/systemd/system/
}

if [[ $1 == enable-updates ]]; then
    [[ -x "$app/.venv/bin/python" && -f /etc/welcomepi.env ]] || die "Run the install step first."
    install_updater
    systemctl daemon-reload
    exec 9>&-
    systemctl enable --now welcomepi-update.timer
    echo "Automatic updates enabled. Check with systemctl list-timers welcomepi-update.timer"
    exit 0
fi

apt-get update
apt-get install -y --no-install-recommends \
    python3-venv python3-kms++ kms++-utils edid-decode python3-pil python3-pymongo \
    python3-dnspython python3-paho-mqtt python3-qrcode python3-serial python3-usb1 \
    libusb-1.0-0 i2c-tools iproute2 ca-certificates fonts-dejavu-core librsvg2-bin tzdata
if ! apt-get install -y --no-install-recommends fonts-roboto-unhinted; then
    echo "WARNING: Could not install Roboto. WelcomePi can use DejaVu Sans." >&2
fi

getent group welcomepi >/dev/null || groupadd --system welcomepi
getent group i2c >/dev/null || groupadd --system i2c
if ! id -u welcomepi >/dev/null 2>&1; then
    useradd --system --gid welcomepi --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin welcomepi
fi
if [[ -L "$app/current" ]]; then
    install_updater
else
    install -d -m 0755 "$app" "$app/welcomepi" "$app/pi0"
    /usr/bin/python3 -m venv --system-site-packages "$app/.venv"
    "$app/.venv/bin/python" -m pip --disable-pip-version-check install -r "$source_dir/requirements.txt"
    "$app/.venv/bin/python" -B -c \
        'from PIL import Image; import pykms, pymongo, paho.mqtt.client, qrcode, nfc; print("Pillow", Image.__version__, "and kiosk dependencies imported")'

    install -m 0644 "$source_dir"/welcomepi/*.py "$app/welcomepi/"
    for dir in welcomepi welcomepi/shop_tiles; do
        [[ -d "$source_dir/$dir" && ! -L "$source_dir/$dir" ]] || continue
        install -d -m 0755 "$app/$dir"
        find "$source_dir/$dir" -maxdepth 1 -type f -iname '*.svg' -exec install -m 0644 -t "$app/$dir/" -- {} +
    done
    install -m 0644 "$source_dir/pi0/check.py" "$app/pi0/check.py"
    install -m 0644 "$source_dir/requirements.txt" "$app/requirements.txt"
fi
if [[ ! -e /etc/welcomepi.env ]]; then
    install -m 0600 "$source_dir/welcomepi.env.example" /etc/welcomepi.env
    if [[ $board == pi5 ]]; then
        # The Pi 5's /dev/serial0 uses the debug header, separate from GPIO 14/15.
        sed -i 's|^WELCOMEPI_NFC_PORT=/dev/serial0$|WELCOMEPI_NFC_PORT=/dev/ttyAMA0|' /etc/welcomepi.env
    fi
fi
# Keep boot maintenance independent of the kiosk venv and automatic runtime updates.
helper=/usr/local/lib/welcomepi
install -d -m 0755 "$helper" /usr/local/bin
install -m 0644 "$source_dir/pi0/configure_boot.py" "$helper/"
install -m 0755 "$source_dir/pi0/resolution.py" "$helper/"
ln -sfnT "$helper/resolution.py" /usr/local/bin/welcomepi-resolution
/usr/bin/python3 -EsB "$helper/configure_boot.py"
install -m 0644 "$source_dir/welcomepi.service" /etc/systemd/system/welcomepi.service
systemctl daemon-reload
exec 9>&-
systemctl try-restart welcomepi.service

echo "Installed. Configure credentials with sudoedit /etc/welcomepi.env, then sudo reboot."
echo "After reconnecting: cd ~/WelcomePi && sudo bash setup.sh check"
echo "Start at boot and show the board: sudo systemctl enable --now welcomepi.service"
