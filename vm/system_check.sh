#!/usr/bin/env bash
# Épreuve sans LLM : VM d'audit neuve, mesure dans la VM, session GPU de l'hôte intacte.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
L="uv run --quiet labeur vm"
cleanup() { $L rm sys-audit >/dev/null 2>&1 || true; }
trap cleanup EXIT
cleanup

before=$(pgrep -x gnome-shell)
$L up sys-audit --role audit
if $L exec sys-audit 'timeout 3 bash -c "</dev/tcp/1.1.1.1/443"'; then echo "audit : Internet joignable"; exit 1; fi
$L push sys-audit scenarios/somme/mesure.py /home/labeur/mesure.py
out=$($L exec sys-audit 'python3 /home/labeur/mesure.py')
echo "$out" | grep -q '"valeur": 55'
if $L exec sys-audit 'grep -l 0x10de /sys/bus/pci/devices/*/vendor'; then echo "audit : carte NVIDIA visible"; exit 1; fi
after=$(pgrep -x gnome-shell)
[ "$before" = "$after" ]
echo "audit VM : mesure 55, sans réseau, sans GPU, session hôte intacte"

rm -rf /tmp/labeur-quest-vm
uv run --quiet labeur --home /tmp/labeur-quest-vm quest run scenarios/somme/quest.toml scenarios/somme/cycle.json --work scenarios/somme --vm | grep -q '"evidence_level": "repliquee"'
echo "cycle : confirmé, audité et répliqué dans une VM d'audit neuve"
