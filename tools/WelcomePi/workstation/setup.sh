#!/usr/bin/env bash
set -euo pipefail

usage() { echo "Usage: bash workstation/setup.sh USER@PI-HOST"; }
if [[ $# == 1 && $1 == --help ]]; then usage; exit 0; fi
if [[ $# != 1 || -z $1 || $1 == -* ]]; then usage >&2; exit 2; fi

target=$1
cd -- "$(dirname -- "$0")/.."
# Send only the deployment files. A checkout can also contain a real .env,
# private test data, caches, and a workstation virtual environment.
artwork=()
shopt -s dotglob
for dir in welcomepi welcomepi/shop_tiles; do
    [[ -d $dir && ! -L $dir ]] || continue
    for svg in "$dir"/*.[sS][vV][gG]; do
        if [[ -f $svg && ! -L $svg ]]; then artwork+=("$svg"); fi
    done
done
shopt -u dotglob
tar -cf - setup.sh workstation/setup.sh setup-pi0.MD README.md requirements.txt welcomepi.service \
    welcomepi.env.example pi0/configure_boot.py pi0/resolution.py pi0/check.py welcomepi/*.py "${artwork[@]}" \
    deploy/update.py deploy/release.py deploy/current.conf deploy/welcomepi-update{.service,.timer,-boot.service,-verify.service} |
    ssh -T -- "$target" 'set -eu; umask 077; mkdir -p "$HOME/WelcomePi"; tar -xf - -C "$HOME/WelcomePi"'

printf 'Copied WelcomePi. Connect with ssh %s and run:\n' "$target"
echo '  cd ~/WelcomePi && sudo bash setup.sh install'
