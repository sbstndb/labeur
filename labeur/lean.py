"""Vérification Lean. Un théorème n'est accepté que si Lean l'accepte sans sorry."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

DEFAULT_LEAN = Path("/media/sbstndbs/JEUX/labeur-data/lean/lean-4.37.1-linux/bin/lean")
SORRY = re.compile(r"\bsorry\b")
AXIOM = re.compile(r"\baxiom\b")


class LeanError(Exception):
    """Preuve Lean refusée."""


def lean_bin() -> Path | None:
    env = os.environ.get("LABEUR_LEAN")
    if env and Path(env).is_file():
        return Path(env)
    found = shutil.which("lean")
    if found:
        return Path(found)
    if DEFAULT_LEAN.is_file():
        return DEFAULT_LEAN
    return None


def check_proof(path: Path) -> dict:
    """Compile le fichier. Refuse sorry, axiom, et tout échec de Lean."""
    path = Path(path)
    source = path.read_text(encoding="utf-8")
    if SORRY.search(source):
        raise LeanError("la preuve contient sorry")
    if AXIOM.search(source):
        raise LeanError("la preuve déclare un axiome")
    binary = lean_bin()
    if binary is None:
        raise LeanError("Lean est absent")
    done = subprocess.run(
        [str(binary), str(path)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    output = (done.stdout + done.stderr).strip()
    if done.returncode:
        raise LeanError(output or f"Lean a échoué ({done.returncode})")
    if "sorry" in output or "declaration uses" in output:
        raise LeanError(output)
    return {"lean": str(binary), "fichier": path.name, "sortie": output}
