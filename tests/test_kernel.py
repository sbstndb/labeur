import hashlib
from pathlib import Path

import pytest

from labeur.kernel import Kernel, KernelError


@pytest.fixture
def kernel(tmp_path: Path) -> Kernel:
    item = Kernel(tmp_path / "home")
    yield item
    item.close()


def _proof(kernel: Kernel, tmp_path: Path, text: str = "preuve") -> str:
    path = tmp_path / f"{text}.txt"
    path.write_text(text, encoding="utf-8")
    return kernel.put_artifact(path)


def test_support_requires_artifact(kernel: Kernel) -> None:
    claim = kernel.add_claim("une observation")
    with pytest.raises(KernelError):
        kernel.support(claim, [])


def test_refutation_suspends_dependent_but_not_refinement(kernel: Kernel, tmp_path: Path) -> None:
    digest = _proof(kernel, tmp_path)
    h1 = kernel.add_claim("H1")
    h2 = kernel.add_claim("H2")
    h3 = kernel.add_claim("H3")
    kernel.add_justification(h2, [h1], [digest], "dépend de H1")
    kernel.add_link(h1, h3, "raffine")
    kernel.support(h1, [digest])
    kernel.support(h2, [digest])
    kernel.support(h3, [digest])

    kernel.refute(h1, [digest])
    states = {row["id"]: row["state"] for row in kernel.status()["claims"]}
    assert states[h1] == "refutee"
    assert states[h2] == "suspendue"
    assert states[h3] == "soutenue"
    assert kernel.check() == []


def test_second_justification_keeps_claim_standing(kernel: Kernel, tmp_path: Path) -> None:
    digest = _proof(kernel, tmp_path)
    h1 = kernel.add_claim("H1")
    alt = kernel.add_claim("autre prémisse")
    h2 = kernel.add_claim("H2")
    kernel.add_justification(h2, [h1], [digest])
    kernel.add_justification(h2, [alt], [digest])
    kernel.support(h1, [digest])
    kernel.support(alt, [digest])
    kernel.support(h2, [digest])
    kernel.refute(h1, [digest])
    states = {row["id"]: row["state"] for row in kernel.status()["claims"]}
    assert states[h2] == "soutenue"


def test_support_accepts_one_standing_justification(kernel: Kernel, tmp_path: Path) -> None:
    digest = _proof(kernel, tmp_path)
    weak = kernel.add_claim("prémisse encore ouverte")
    strong = kernel.add_claim("prémisse soutenue")
    claim = kernel.add_claim("conclusion")
    kernel.add_justification(claim, [weak], [digest])
    kernel.add_justification(claim, [strong], [digest])
    kernel.support(strong, [digest])
    kernel.support(claim, [digest])
    states = {row["id"]: row["state"] for row in kernel.status()["claims"]}
    assert states[claim] == "soutenue"
    assert kernel.check() == []


def test_reopen_restores_dependent_to_open(kernel: Kernel, tmp_path: Path) -> None:
    digest = _proof(kernel, tmp_path, "premiere")
    newer = _proof(kernel, tmp_path, "replication")
    h1 = kernel.add_claim("H1")
    h2 = kernel.add_claim("H2")
    kernel.add_justification(h2, [h1], [digest])
    kernel.support(h1, [digest])
    kernel.support(h2, [digest])
    kernel.refute(h1, [digest])
    kernel.reopen(h1, [newer])
    states = {row["id"]: row["state"] for row in kernel.status()["claims"]}
    assert states[h1] == "ouverte"
    assert states[h2] == "ouverte"


def test_refuted_consequence_opens_question(kernel: Kernel, tmp_path: Path) -> None:
    digest = _proof(kernel, tmp_path)
    h1 = kernel.add_claim("H1")
    h2 = kernel.add_claim("H2")
    kernel.add_justification(h2, [h1], [digest])
    kernel.support(h1, [digest])
    kernel.support(h2, [digest])
    kernel.refute(h2, [digest])
    questions = kernel.status()["questions"]
    assert len(questions) == 1
    assert questions[0]["kind"] == "conflit"
    assert h1 in questions[0]["statement"]
    states = {row["id"]: row["state"] for row in kernel.status()["claims"]}
    assert states[h1] == "soutenue"


def test_chain_propagates(kernel: Kernel, tmp_path: Path) -> None:
    digest = _proof(kernel, tmp_path)
    h1 = kernel.add_claim("H1")
    h2 = kernel.add_claim("H2")
    h3 = kernel.add_claim("H3")
    kernel.add_justification(h2, [h1], [digest])
    kernel.add_justification(h3, [h2], [digest])
    kernel.support(h1, [digest])
    kernel.support(h2, [digest])
    kernel.support(h3, [digest])
    kernel.refute(h1, [digest])
    states = {row["id"]: row["state"] for row in kernel.status()["claims"]}
    assert states[h2] == "suspendue"
    assert states[h3] == "suspendue"


def test_score_requires_protocol(kernel: Kernel) -> None:
    claim = kernel.add_claim("H1")
    with pytest.raises(KernelError):
        kernel.set_score(claim, 1.2, "")
    protocol = kernel.add_claim("protocole gelé", kind="protocole")
    kernel.set_score(claim, 1.2, protocol)


def test_history_is_append_only(kernel: Kernel, tmp_path: Path) -> None:
    digest = _proof(kernel, tmp_path)
    claim = kernel.add_claim("H1")
    kernel.support(claim, [digest])
    before = kernel.events()
    kernel.refute(claim, [digest])
    after = kernel.events()
    assert after[: len(before)] == before
    assert after[-1]["kind"] == "propagation"
    assert any(event["kind"] == "refutation" for event in after)


def test_check_finds_planted_errors(kernel: Kernel, tmp_path: Path) -> None:
    digest = _proof(kernel, tmp_path, "archive")
    claim = kernel.add_claim("résultat")
    kernel.support(claim, [digest])

    obj = kernel.archive / digest[:2] / digest
    obj.write_bytes(b"contenu altere")
    codes = {finding.code for finding in kernel.check()}
    assert "empreinte" in codes

    original = b"archive"
    assert hashlib.sha256(original).hexdigest() == digest
    obj.write_bytes(original)
    assert kernel.check() == []

    kernel.db.execute(
        "UPDATE claims SET state = 'soutenue' WHERE id = ?",
        (claim,),
    )
    kernel.db.execute("DELETE FROM claim_evidence WHERE claim_id = ?", (claim,))
    kernel.db.commit()
    codes = {finding.code for finding in kernel.check()}
    assert "soutien_sans_preuve" in codes


def test_check_finds_supported_claim_with_refuted_premise(kernel: Kernel, tmp_path: Path) -> None:
    digest = _proof(kernel, tmp_path)
    h1 = kernel.add_claim("H1")
    h2 = kernel.add_claim("H2")
    kernel.add_justification(h2, [h1], [digest])
    kernel.support(h1, [digest])
    kernel.support(h2, [digest])
    kernel.db.execute("UPDATE claims SET state = 'refutee' WHERE id = ?", (h1,))
    kernel.db.commit()
    codes = {finding.code for finding in kernel.check()}
    assert "soutien_premisse" in codes
    assert "propagation_absente" in codes
