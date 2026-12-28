#!/usr/bin/env bash
# Prépare QEMU et l'image de base des VM CPU et d'audit. Sans root, sans GPU.
# Relançable : chaque étape déjà faite est sautée.
set -euo pipefail

ROOT=${LABEUR_HOME:-/media/sbstndbs/JEUX/labeur-data}/vm
UBUNTU=https://cloud-images.ubuntu.com/noble/current

mkdir -p "$ROOT"/{debs,qemu,images,keys,instances}

step() { printf '== %s\n' "$*"; }

step "QEMU local"
if [ ! -x "$ROOT/qemu/usr/bin/qemu-system-x86_64" ]; then
  cd "$ROOT/debs"
  # shellcheck disable=SC2046
  apt-get download $(apt-get -s install --no-install-recommends qemu-system-x86 qemu-utils 2>/dev/null | awk '/^Inst/{print $2}')
  for f in *.deb; do dpkg -x "$f" "$ROOT/qemu"; done
fi
export LD_LIBRARY_PATH="$ROOT/qemu/usr/lib/x86_64-linux-gnu"
QEMU="$ROOT/qemu/usr/bin/qemu-system-x86_64"
QIMG="$ROOT/qemu/usr/bin/qemu-img"

step "image Ubuntu"
cd "$ROOT/images"
IMG=noble-server-cloudimg-amd64.img
if [ ! -f "$IMG" ]; then
  curl -sfLO "$UBUNTU/$IMG"
  curl -sfL "$UBUNTU/SHA256SUMS" | grep "[ *]$IMG\$" | sha256sum -c -
fi

[ -f "$ROOT/keys/id_ed25519" ] || ssh-keygen -q -t ed25519 -N '' -C labeur-vm -f "$ROOT/keys/id_ed25519"

if [ -f base.qcow2 ]; then step "image de base déjà prête"; exit 0; fi

step "image de base : installation (réseau ouvert, sans GPU)"
WORK=$(mktemp -d "$ROOT/images/build.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
mkdir "$WORK/seed"
echo "instance-id: labeur-base" > "$WORK/seed/meta-data"
cat > "$WORK/seed/user-data" <<EOF
#cloud-config
hostname: labeur
users:
  - name: labeur
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys: ["$(cat "$ROOT/keys/id_ed25519.pub")"]
ssh_pwauth: false
write_files:
  - path: /root/provision.sh
    permissions: "0755"
    content: |
      #!/bin/bash
      set -euxo pipefail
      export DEBIAN_FRONTEND=noninteractive
      apt-get -qq update
      apt-get -qq install -y --no-install-recommends build-essential git python3-venv python3-dev rsync
      python3 -m venv /opt/venv
      /opt/venv/bin/pip install -q --no-cache-dir numpy pytest
      chown -R labeur:labeur /opt/venv
      echo 'PATH="/opt/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"' > /etc/environment
      systemctl disable --now apt-daily.timer apt-daily-upgrade.timer unattended-upgrades || true
      touch /etc/cloud/cloud-init.disabled
      apt-get clean
      fstrim -a || true
      touch /root/PROVISION_OK
      sync
runcmd:
  - [bash, -c, "/root/provision.sh > /dev/ttyS1 2>&1 && echo LABEUR_BASE_OK > /dev/ttyS1 || echo LABEUR_BASE_FAIL > /dev/ttyS1; sync; poweroff"]
EOF
xorriso -as mkisofs -quiet -V cidata -J -r -o "$WORK/seed.iso" "$WORK/seed"
"$QIMG" convert -O qcow2 "$IMG" "$WORK/base.qcow2"
"$QIMG" resize -q "$WORK/base.qcow2" 40G
timeout 3000 "$QEMU" -L "$ROOT/qemu/usr/share/qemu" -L "$ROOT/qemu/usr/share/seabios" -L "$ROOT/qemu/usr/lib/ipxe/qemu" \
  -machine q35,accel=kvm -cpu host -smp 6 -m 4096 -display none -monitor none \
  -drive "file=$WORK/base.qcow2,if=virtio,discard=unmap,cache=unsafe" \
  -drive "file=$WORK/seed.iso,if=virtio,format=raw,readonly=on" \
  -netdev user,id=n0 -device virtio-net-pci,netdev=n0,romfile= \
  -device virtio-rng-pci -serial "file:$ROOT/images/console.log" -serial "file:$ROOT/images/build.log" -no-reboot
grep -q LABEUR_BASE_OK "$ROOT/images/build.log" || { tail -40 "$ROOT/images/build.log"; echo "échec : voir $ROOT/images/build.log"; exit 1; }
chmod 0444 "$WORK/base.qcow2"
mv "$WORK/base.qcow2" base.qcow2
step "image de base prête"
"$QIMG" info base.qcow2 | grep -E 'virtual|disk size'
