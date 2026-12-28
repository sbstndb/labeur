import json
from pathlib import Path

import pytest

from labeur import gpu
from labeur.gpu import GpuError, GpuQueue


def _job(path: Path, vram: int = 16) -> Path:
    path.mkdir()
    (path / "job.json").write_text(json.dumps({
        "commande": ["python3", "-c", "print('ok')"],
        "vram_mio": vram,
        "delai_s": 30,
    }))
    return path


def test_submit_and_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu, "gpu_free_mib", lambda: 8000)
    queue = GpuQueue(tmp_path)
    queue.submit(_job(tmp_path / "petit"), "petit")
    done = queue.run_next()
    assert done is not None
    assert done["state"] == "fini"
    assert (tmp_path / "gpu" / "jobs" / "petit" / "run.log").read_text().strip() == "ok"


def test_refuses_when_vram_is_short(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gpu, "gpu_free_mib", lambda: 1000)
    queue = GpuQueue(tmp_path)
    queue.submit(_job(tmp_path / "gros", vram=512), "gros")
    with pytest.raises(GpuError, match="libres"):
        queue.run_next()
    assert queue.list()[0]["state"] == "en_file"
