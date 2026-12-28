"""File GPU sur l'hôte. La carte reste au pilote de l'hôte, la session continue.

Un travail est un dossier qui contient `job.json` :
  {"commande": ["python3", "train.py"], "vram_mio": 4096, "delai_s": 3600}
Il tourne sous le compte de l'utilisateur, seulement si la VRAM libre suffit.
Ce n'est pas une VM : le code GPU voit le pilote et les fichiers de l'hôte.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from labeur.vm import gpu_free_mib

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
RESERVE_MIB = 2048  # laissés libres pour le bureau et les autres processus


class GpuError(Exception):
    """Travail GPU refusé ou échoué."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class GpuQueue:
    def __init__(self, home: Path):
        self.root = Path(home) / "gpu"
        self.jobs = self.root / "jobs"
        self.jobs.mkdir(parents=True, exist_ok=True)
        self.lock = self.root / "lock"

    def _dir(self, name: str) -> Path:
        if not NAME_RE.fullmatch(name):
            raise GpuError(f"nom de travail invalide : {name}")
        return self.jobs / name

    def _state(self, name: str) -> dict:
        path = self._dir(name) / "state.json"
        if not path.is_file():
            raise GpuError(f"travail inconnu : {name}")
        return json.loads(path.read_text())

    def _write(self, name: str, state: dict) -> None:
        (self._dir(name) / "state.json").write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n")

    def submit(self, src: Path, name: str | None = None) -> str:
        src = Path(src)
        spec_path = src / "job.json"
        if not spec_path.is_file():
            raise GpuError(f"job.json absent dans {src}")
        spec = json.loads(spec_path.read_text())
        cmd = spec.get("commande")
        if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) for x in cmd):
            raise GpuError("commande doit être une liste de chaînes")
        vram = int(spec.get("vram_mio", 0))
        delay = int(spec.get("delai_s", 3600))
        if vram < 0 or delay <= 0:
            raise GpuError("vram_mio ou delai_s invalide")
        name = name or src.name
        dest = self._dir(name)
        if dest.exists():
            raise GpuError(f"travail déjà présent : {name}")
        shutil.copytree(src, dest, symlinks=False)
        self._write(name, {
            "name": name,
            "state": "en_file",
            "commande": cmd,
            "vram_mio": vram,
            "delai_s": delay,
            "soumis": _now(),
        })
        return name

    def list(self) -> list[dict]:
        rows = []
        for path in sorted(self.jobs.glob("*/state.json")):
            rows.append(json.loads(path.read_text()))
        return rows

    def _busy(self) -> str | None:
        if not self.lock.exists():
            return None
        try:
            pid = int(self.lock.read_text())
            os.kill(pid, 0)
        except (OSError, ValueError):
            self.lock.unlink(missing_ok=True)
            return None
        return self.lock.read_text().strip()

    def run_next(self) -> dict | None:
        """Lance le premier travail en file si la VRAM libre suffit. Un seul à la fois."""
        if self._busy():
            raise GpuError("un travail GPU tourne déjà")
        pending = [row for row in self.list() if row["state"] == "en_file"]
        if not pending:
            return None
        job = pending[0]
        free = gpu_free_mib()
        need = job["vram_mio"] + RESERVE_MIB
        if free < need:
            raise GpuError(
                f"{free} Mio libres, {need} demandés ({job['vram_mio']} + {RESERVE_MIB} de réserve)"
            )
        return self._run(job["name"])

    def _run(self, name: str) -> dict:
        state = self._state(name)
        work = self._dir(name)
        log = work / "run.log"
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(work),
            "CUDA_VISIBLE_DEVICES": "0",
            "LANG": "C.UTF-8",
        }
        cmd = list(state["commande"])
        state.update(state="en_cours", debut=_now(), vram_libre_avant=gpu_free_mib())
        self._write(name, state)
        with log.open("wb") as out:
            proc = subprocess.Popen(
                cmd, cwd=work, env=env, stdout=out, stderr=subprocess.STDOUT, start_new_session=True
            )
            self.lock.write_text(str(proc.pid))
            try:
                code = proc.wait(timeout=state["delai_s"])
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                code = 124
        self.lock.unlink(missing_ok=True)
        state.update(
            state="fini" if code == 0 else "echoue",
            code=code,
            fin=_now(),
            vram_libre_apres=gpu_free_mib(),
        )
        self._write(name, state)
        return state


def host_python() -> str:
    venv = Path("/home/sbstndbs/.venv/bin/python")
    return str(venv) if venv.is_file() else "python3"
