"""VM QEMU/KVM jetables. Le GPU reste sur l'hôte.

Rôles :
- cpu   : exploration, code, Lean. Pas de réseau, sauf demande explicite.
- audit : disque toujours neuf, jamais de réseau ni de GPU.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

ROLES = ("cpu", "audit")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")


class VMError(Exception):
    """Opération de VM refusée ou échouée."""


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def _checked(cmd: list[str], **kw) -> str:
    done = _run(cmd, **kw)
    if done.returncode:
        raise VMError(f"{cmd[0]} : {(done.stderr or done.stdout).strip()}")
    return done.stdout.strip()


def gpu_free_mib() -> int:
    out = _checked(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"])
    return int(out.splitlines()[0])


class VMs:
    def __init__(self, home: Path):
        self.root = Path(home) / "vm"
        self.qemu = self.root / "qemu"
        self.base = self.root / "images" / "base.qcow2"
        self.key = self.root / "keys" / "id_ed25519"
        self.instances = self.root / "instances"

    # -- état ---------------------------------------------------------------

    def _dir(self, name: str) -> Path:
        if not NAME_RE.fullmatch(name):
            raise VMError(f"nom de VM invalide : {name}")
        return self.instances / name

    def _meta(self, name: str) -> dict:
        path = self._dir(name) / "vm.json"
        if not path.is_file():
            raise VMError(f"VM inconnue : {name}")
        return json.loads(path.read_text())

    def pid(self, name: str) -> int | None:
        """PID du QEMU de cette VM, ou None. Vérifie que le PID n'a pas été recyclé."""
        d = self._dir(name)
        try:
            pid = int((d / "pid").read_text())
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        except (OSError, ValueError):
            return None
        return pid if str(d / "disk.qcow2").encode() in cmdline else None

    def list(self) -> list[dict]:
        rows = []
        for path in sorted(self.instances.glob("*/vm.json")):
            meta = json.loads(path.read_text())
            meta["running"] = self.pid(meta["name"]) is not None
            rows.append(meta)
        return rows

    # -- cycle de vie -------------------------------------------------------

    def up(
        self,
        name: str,
        role: str = "cpu",
        cpus: int = 4,
        memory: int = 4096,
        internet: bool = False,
        min_free_vram: int = 4096,
    ) -> dict:
        if role not in ROLES:
            raise VMError(f"rôle inconnu : {role}")
        if internet and role != "cpu":
            raise VMError("seule une VM cpu peut avoir Internet")
        if not self.base.is_file():
            raise VMError("image de base absente : lancer vm/setup.sh")
        d = self._dir(name)
        if self.pid(name):
            raise VMError(f"{name} tourne déjà")
        if d.exists():
            old = self._meta(name)
            if role == "audit" or old["role"] != role:
                raise VMError(f"{name} existe déjà : une VM d'audit part d'un disque neuf, un rôle ne change pas")
        d.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, LD_LIBRARY_PATH=str(self.qemu / "usr/lib/x86_64-linux-gnu"))
        disk = d / "disk.qcow2"
        if not disk.exists():
            _checked(
                [str(self.qemu / "usr/bin/qemu-img"), "create", "-q", "-f", "qcow2",
                 "-b", str(self.base), "-F", "qcow2", str(disk)],
                env=env,
            )
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        meta = {"name": name, "role": role, "port": port, "cpus": cpus, "memory": memory, "internet": internet}
        (d / "vm.json").write_text(json.dumps(meta, indent=2) + "\n")

        # restrict=on coupe l'invité de l'hôte, du réseau local et d'Internet.
        net = f"user,id=n0,restrict={'off' if internet else 'on'},hostfwd=tcp:127.0.0.1:{port}-:22"
        share = self.qemu / "usr"
        cmd = [
            str(share / "bin/qemu-system-x86_64"),
            "-L", str(share / "share/qemu"), "-L", str(share / "share/seabios"),
            "-name", f"labeur-{name}", "-machine", "q35,accel=kvm", "-cpu", "host",
            "-smp", str(cpus), "-m", str(memory), "-display", "none", "-monitor", "none",
            "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
            "-drive", f"file={disk},if=virtio,discard=unmap",
            "-netdev", net, "-device", "virtio-net-pci,netdev=n0,romfile=",
            "-device", "virtio-rng-pci", "-serial", f"file:{d / 'console.log'}",
        ]
        # Pas de -daemonize : il est incompatible avec spawn=deny et elevateprivileges=deny.
        with (d / "qemu.log").open("wb") as log:
            proc = subprocess.Popen(
                cmd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True
            )
        (d / "pid").write_text(f"{proc.pid}\n")
        (d / "known_hosts").unlink(missing_ok=True)
        self._wait_ssh(name)
        return meta

    def _ssh(self, name: str) -> list[str]:
        meta, d = self._meta(name), self._dir(name)
        return [
            "ssh", "-F", "none", "-i", str(self.key), "-p", str(meta["port"]),
            "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={d / 'known_hosts'}", "-o", "LogLevel=ERROR",
            "-o", "ConnectTimeout=5", "-o", "ForwardAgent=no", "labeur@127.0.0.1",
        ]

    def _wait_ssh(self, name: str, timeout: float = 120) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.pid(name) is None:
                raise VMError(f"{name} s'est arrêtée : voir {self._dir(name) / 'qemu.log'}")
            if _run([*self._ssh(name), "true"]).returncode == 0:
                return
            time.sleep(1)
        raise VMError(f"{name} ne répond pas en SSH")

    def exec(self, name: str, command: str, check: bool = False) -> int:
        code = subprocess.run([*self._ssh(name), command]).returncode
        if check and code:
            raise VMError(f"commande échouée dans {name} ({code})")
        return code

    def capture(self, name: str, command: str) -> tuple[str, str, int]:
        done = subprocess.run([*self._ssh(name), command], capture_output=True, text=True)
        return done.stdout, done.stderr, done.returncode

    def shell(self, name: str) -> int:
        return subprocess.run(self._ssh(name)).returncode

    def push(self, name: str, src: Path, dst: str) -> None:
        self._rsync(name, [str(src), f"labeur@127.0.0.1:{dst}"])

    def pull(self, name: str, src: str, dst: Path) -> None:
        # Un lien symbolique posé par l'invité ne doit pas mener à un fichier de l'hôte.
        self._rsync(name, ["--no-links", f"labeur@127.0.0.1:{src}", str(dst)])

    def _rsync(self, name: str, args: list[str]) -> None:
        ssh = " ".join(f"'{part}'" for part in self._ssh(name)[:-1])
        _checked(["rsync", "-a", "-e", ssh, *args])

    def down(self, name: str) -> None:
        pid = self.pid(name)
        if pid is not None:
            _run([*self._ssh(name), "sudo systemctl poweroff"])
            for _ in range(60):
                if self.pid(name) is None:
                    break
                time.sleep(0.5)
            else:
                os.kill(pid, signal.SIGTERM)
                time.sleep(1)
        return

    def rm(self, name: str) -> None:
        self._meta(name)
        self.down(name)
        shutil.rmtree(self._dir(name))
