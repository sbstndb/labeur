import json
from pathlib import Path

import pytest

from labeur.lean import LeanError, check_proof, lean_bin
from labeur.quest import Quest, QuestError, load_config, run_script

ROOT = Path(__file__).resolve().parents[1]
SOMME = ROOT / "scenarios" / "somme"


def test_scripted_cycle_replicates(tmp_path: Path) -> None:
    result = run_script(tmp_path / "home", SOMME / "quest.toml", SOMME / "cycle.json", SOMME)
    claims = {row["id"]: row for row in result["etat"]["claims"]}
    assert claims["c0001"]["state"] == "soutenue"
    assert claims["c0001"]["evidence_level"] == "repliquee"
    assert result["erreurs"] == []


def test_wrong_prediction_is_refuted(tmp_path: Path) -> None:
    result = run_script(tmp_path / "home", SOMME / "quest.toml", SOMME / "faux.json", SOMME)
    claims = {row["id"]: row for row in result["etat"]["claims"]}
    assert claims["c0001"]["state"] == "refutee"


def test_exploration_cannot_spend_audit_reserve(tmp_path: Path) -> None:
    config = load_config(SOMME / "quest.toml")
    quest = Quest(tmp_path / "home", config)
    try:
        quest.accept_framing()
        claim = quest.frame([{"statement": "une piste"}])[0]
        quest.choose(claim)
        note = tmp_path / "note.txt"
        note.write_text("x")
        limit = config["budget_s"] - config["reserve_s"]
        with pytest.raises(QuestError, match="réserve"):
            quest.explore(claim, note, "trop long", seconds=limit + 1)
    finally:
        quest.close()


def test_role_views_hide_what_they_must(tmp_path: Path) -> None:
    run_script(tmp_path / "home", SOMME / "quest.toml", SOMME / "cycle.json", SOMME)
    quest = Quest(tmp_path / "home", load_config(SOMME / "quest.toml"))
    try:
        director = quest.view("directeur")
        assert "budget" in director
        assert any(claim["state"] == "soutenue" for claim in director["claims"])
        researcher = quest.view("chercheur")
        assert "budget" not in researcher
        auditor = quest.view("auditeur")
        assert "recit" not in json.dumps(auditor)
        assert auditor["protocole"]["attendu"] == 55
        replicator = quest.view("replicateur")
        assert set(replicator) == {"protocole"}
        blind = quest.view("relecteur")
        dumped = json.dumps(blind)
        assert '"state"' not in dumped
        assert "soutenue" not in dumped
        assert "repliquee" not in dumped
    finally:
        quest.close()


def test_framing_waits_for_human(tmp_path: Path) -> None:
    quest = Quest(tmp_path / "home", load_config(SOMME / "quest.toml"))
    try:
        claim = quest.frame([{"statement": "une piste"}])[0]
        with pytest.raises(QuestError, match="validation humaine"):
            quest.choose(claim)
    finally:
        quest.close()


@pytest.mark.skipif(lean_bin() is None, reason="Lean absent")
def test_lean_accepts_true_and_rejects_false() -> None:
    report = check_proof(ROOT / "scenarios" / "lean" / "vrai.lean")
    assert report["fichier"] == "vrai.lean"
    with pytest.raises(LeanError):
        check_proof(ROOT / "scenarios" / "lean" / "faux.lean")
