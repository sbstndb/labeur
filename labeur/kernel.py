"""Registre SQLite, archive adressée par empreinte, propagation déterministe."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

STATES = (
    "ouverte",
    "en_test",
    "soutenue",
    "refutee",
    "non_concluante",
    "suspendue",
)
EVIDENCE_LEVELS = ("exploratoire", "confirmee", "rejouee", "repliquee")
KINDS = ("conjecture", "observation", "theoreme", "protocole", "question")
LINK_KINDS = ("inspire", "raffine")
BLOCKING = frozenset({"refutee", "suspendue"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claims (
    id TEXT PRIMARY KEY,
    statement TEXT NOT NULL,
    kind TEXT NOT NULL,
    state TEXT NOT NULL,
    evidence_level TEXT NOT NULL,
    local_score REAL,
    score_protocol TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
    digest TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    size INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS claim_evidence (
    claim_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (claim_id, digest)
);
CREATE TABLE IF NOT EXISTS justifications (
    id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL,
    note TEXT NOT NULL,
    fallen INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS justification_premises (
    justification_id TEXT NOT NULL,
    premise_id TEXT NOT NULL,
    PRIMARY KEY (justification_id, premise_id)
);
CREATE TABLE IF NOT EXISTS justification_artifacts (
    justification_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (justification_id, digest)
);
CREATE TABLE IF NOT EXISTS links (
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (src, dst, kind)
);
CREATE TABLE IF NOT EXISTS questions (
    id TEXT PRIMARY KEY,
    claim_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    statement TEXT NOT NULL,
    open INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL
);
"""


class KernelError(Exception):
    """Refus du noyau : la mutation demandée violerait une règle."""


@dataclass(frozen=True)
class Finding:
    code: str
    detail: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Kernel:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.archive = self.home / "archive" / "objects"
        self.db_path = self.home / "registry.sqlite"
        self.home.mkdir(parents=True, exist_ok=True)
        self.archive.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.db_path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def _event(self, kind: str, payload: dict) -> None:
        self.db.execute(
            "INSERT INTO events (at, kind, payload) VALUES (?, ?, ?)",
            (_now(), kind, json.dumps(payload, ensure_ascii=False, sort_keys=True)),
        )

    def _next_id(self, prefix: str) -> str:
        row = self.db.execute(
            "SELECT value FROM meta WHERE key = ?", (f"seq:{prefix}",)
        ).fetchone()
        n = int(row["value"]) + 1 if row else 1
        self.db.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (f"seq:{prefix}", str(n)),
        )
        return f"{prefix}{n:04d}"

    def _claim(self, claim_id: str) -> sqlite3.Row:
        row = self.db.execute(
            "SELECT * FROM claims WHERE id = ?", (claim_id,)
        ).fetchone()
        if row is None:
            raise KernelError(f"affirmation inconnue : {claim_id}")
        return row

    def add_claim(self, statement: str, kind: str = "conjecture") -> str:
        statement = statement.strip()
        if not statement:
            raise KernelError("énoncé vide")
        if kind not in KINDS:
            raise KernelError(f"type inconnu : {kind}")
        claim_id = self._next_id("c")
        self.db.execute(
            "INSERT INTO claims (id, statement, kind, state, evidence_level) "
            "VALUES (?, ?, ?, 'ouverte', 'exploratoire')",
            (claim_id, statement, kind),
        )
        self._event("claim_ajoutee", {"id": claim_id, "kind": kind, "statement": statement})
        self.db.commit()
        return claim_id

    def put_artifact(self, path: Path) -> str:
        data = Path(path).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        dest = self._object_path(digest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            dest.write_bytes(data)
        self.db.execute(
            "INSERT INTO artifacts (digest, name, size) VALUES (?, ?, ?) "
            "ON CONFLICT(digest) DO NOTHING",
            (digest, Path(path).name, len(data)),
        )
        self._event("artefact", {"digest": digest, "name": Path(path).name, "size": len(data)})
        self.db.commit()
        return digest

    def _object_path(self, digest: str) -> Path:
        return self.archive / digest[:2] / digest

    def _require_artifacts(self, digests: list[str]) -> None:
        if not digests:
            raise KernelError("une preuve exige au moins un artefact")
        for digest in digests:
            row = self.db.execute(
                "SELECT digest FROM artifacts WHERE digest = ?", (digest,)
            ).fetchone()
            if row is None or not self._object_path(digest).is_file():
                raise KernelError(f"artefact absent : {digest}")

    def add_justification(
        self,
        claim_id: str,
        premises: list[str],
        artifacts: list[str],
        note: str = "",
    ) -> str:
        self._claim(claim_id)
        if not premises and not artifacts:
            raise KernelError("une justification exige une prémisse ou une preuve")
        for premise in premises:
            self._claim(premise)
            if premise == claim_id:
                raise KernelError("une affirmation ne peut pas être sa propre prémisse")
        if artifacts:
            self._require_artifacts(artifacts)
        just_id = self._next_id("j")
        self.db.execute(
            "INSERT INTO justifications (id, claim_id, note, fallen) VALUES (?, ?, ?, 0)",
            (just_id, claim_id, note),
        )
        for premise in premises:
            self.db.execute(
                "INSERT INTO justification_premises (justification_id, premise_id) VALUES (?, ?)",
                (just_id, premise),
            )
        for digest in artifacts:
            self.db.execute(
                "INSERT INTO justification_artifacts (justification_id, digest) VALUES (?, ?)",
                (just_id, digest),
            )
        self._event(
            "justification",
            {"id": just_id, "claim": claim_id, "premises": premises, "artifacts": artifacts},
        )
        self.propagate()
        return just_id

    def add_link(self, src: str, dst: str, kind: str) -> None:
        self._claim(src)
        self._claim(dst)
        if kind not in LINK_KINDS:
            raise KernelError(f"lien inconnu : {kind}")
        self.db.execute(
            "INSERT OR IGNORE INTO links (src, dst, kind) VALUES (?, ?, ?)",
            (src, dst, kind),
        )
        self._event("lien", {"src": src, "dst": dst, "kind": kind})
        self.db.commit()

    def set_score(self, claim_id: str, score: float, protocol: str) -> None:
        self._claim(claim_id)
        if not protocol.strip():
            raise KernelError("un score local exige un protocole gelé")
        proto = self._claim(protocol)
        if proto["kind"] != "protocole":
            raise KernelError("le protocole d'un score doit être une affirmation de type protocole")
        self.db.execute(
            "UPDATE claims SET local_score = ?, score_protocol = ? WHERE id = ?",
            (score, protocol, claim_id),
        )
        self._event("score", {"claim": claim_id, "score": score, "protocol": protocol})
        self.db.commit()

    def support(
        self,
        claim_id: str,
        artifacts: list[str],
        level: str = "exploratoire",
    ) -> None:
        claim = self._claim(claim_id)
        if level not in EVIDENCE_LEVELS:
            raise KernelError(f"niveau de preuve inconnu : {level}")
        if claim["state"] == "refutee":
            raise KernelError("une affirmation réfutée doit être rouverte avant d'être soutenue")
        self._require_artifacts(artifacts)
        if not self._has_standing_support(claim_id):
            raise KernelError("aucune justification n'a toutes ses prémisses soutenues")
        for digest in artifacts:
            self.db.execute(
                "INSERT OR IGNORE INTO claim_evidence (claim_id, digest) VALUES (?, ?)",
                (claim_id, digest),
            )
        self.db.execute(
            "UPDATE claims SET state = 'soutenue', evidence_level = ? WHERE id = ?",
            (level, claim_id),
        )
        self._event("soutien", {"claim": claim_id, "artifacts": artifacts, "level": level})
        self.propagate()

    def refute(self, claim_id: str, artifacts: list[str]) -> None:
        self._claim(claim_id)
        self._require_artifacts(artifacts)
        for digest in artifacts:
            self.db.execute(
                "INSERT OR IGNORE INTO claim_evidence (claim_id, digest) VALUES (?, ?)",
                (claim_id, digest),
            )
        self.db.execute(
            "UPDATE claims SET state = 'refutee' WHERE id = ?",
            (claim_id,),
        )
        self._event("refutation", {"claim": claim_id, "artifacts": artifacts})
        self.propagate()

    def reopen(self, claim_id: str, artifacts: list[str]) -> None:
        claim = self._claim(claim_id)
        if claim["state"] != "refutee":
            raise KernelError("seule une affirmation réfutée se rouvre par une preuve nouvelle")
        self._require_artifacts(artifacts)
        for digest in artifacts:
            self.db.execute(
                "INSERT OR IGNORE INTO claim_evidence (claim_id, digest) VALUES (?, ?)",
                (claim_id, digest),
            )
        self.db.execute(
            "UPDATE claims SET state = 'ouverte', evidence_level = 'exploratoire' WHERE id = ?",
            (claim_id,),
        )
        self._event("reouverture", {"claim": claim_id, "artifacts": artifacts})
        self.propagate()

    def mark(self, claim_id: str, state: str) -> None:
        if state not in ("en_test", "non_concluante", "ouverte"):
            raise KernelError(f"transition directe refusée : {state}")
        claim = self._claim(claim_id)
        if claim["state"] == "refutee":
            raise KernelError("une affirmation réfutée ne change pas d'état sans réouverture")
        self.db.execute("UPDATE claims SET state = ? WHERE id = ?", (state, claim_id))
        self._event("etat", {"claim": claim_id, "state": state})
        self.propagate()

    def _premises(self, justification_id: str) -> list[str]:
        rows = self.db.execute(
            "SELECT premise_id FROM justification_premises WHERE justification_id = ? ORDER BY premise_id",
            (justification_id,),
        ).fetchall()
        return [row["premise_id"] for row in rows]

    def _justification_ids(self, claim_id: str) -> list[str]:
        rows = self.db.execute(
            "SELECT id FROM justifications WHERE claim_id = ? ORDER BY id",
            (claim_id,),
        ).fetchall()
        return [row["id"] for row in rows]

    def _justification_stands(self, justification_id: str) -> bool:
        for premise_id in self._premises(justification_id):
            if self._claim(premise_id)["state"] != "soutenue":
                return False
        return True

    def _has_standing_support(self, claim_id: str) -> bool:
        just_ids = self._justification_ids(claim_id)
        if not just_ids:
            return True
        return any(self._justification_stands(just_id) for just_id in just_ids)

    def _live_justification(self, justification_id: str) -> bool:
        for premise_id in self._premises(justification_id):
            if self._claim(premise_id)["state"] in BLOCKING:
                return False
        return True

    def propagate(self) -> list[str]:
        """Applique les règles jusqu'au point fixe. Retourne les changements d'état."""
        changes: list[str] = []
        for _ in range(1000):
            stepped = False
            justifications = self.db.execute("SELECT id, claim_id, fallen FROM justifications").fetchall()
            for just in justifications:
                premises = self._premises(just["id"])
                fallen = 0
                for premise_id in premises:
                    state = self._claim(premise_id)["state"]
                    if state in BLOCKING:
                        fallen = 1
                        break
                if fallen != just["fallen"]:
                    self.db.execute(
                        "UPDATE justifications SET fallen = ? WHERE id = ?",
                        (fallen, just["id"]),
                    )
                    stepped = True
            claims = self.db.execute("SELECT id, state FROM claims").fetchall()
            for claim in claims:
                if claim["state"] == "refutee":
                    continue
                justs = self.db.execute(
                    "SELECT fallen FROM justifications WHERE claim_id = ?",
                    (claim["id"],),
                ).fetchall()
                if not justs:
                    continue
                live = any(row["fallen"] == 0 for row in justs)
                if not live and claim["state"] != "suspendue":
                    self.db.execute(
                        "UPDATE claims SET state = 'suspendue' WHERE id = ?",
                        (claim["id"],),
                    )
                    changes.append(f"{claim['id']} -> suspendue")
                    stepped = True
                elif live and claim["state"] == "suspendue":
                    self.db.execute(
                        "UPDATE claims SET state = 'ouverte' WHERE id = ?",
                        (claim["id"],),
                    )
                    changes.append(f"{claim['id']} -> ouverte")
                    stepped = True
            if not stepped:
                break
        else:
            raise KernelError("la propagation n'a pas atteint de point fixe")
        self._refresh_questions()
        self._event("propagation", {"changes": changes})
        self.db.commit()
        return changes

    def _refresh_questions(self) -> None:
        self.db.execute("UPDATE questions SET open = 0")
        refuted = self.db.execute(
            "SELECT id, statement FROM claims WHERE state = 'refutee'"
        ).fetchall()
        for claim in refuted:
            justs = self.db.execute(
                "SELECT id FROM justifications WHERE claim_id = ?",
                (claim["id"],),
            ).fetchall()
            premises: list[str] = []
            conflict_supported = False
            for just in justs:
                ids = self._premises(just["id"])
                premises.extend(ids)
                if ids and all(self._claim(pid)["state"] == "soutenue" for pid in ids):
                    conflict_supported = True
            premises = sorted(set(premises))
            if not premises:
                continue
            unresolved = [
                pid for pid in premises if self._claim(pid)["state"] != "refutee"
            ]
            if conflict_supported:
                kind = "conflit"
                statement = (
                    f"{claim['id']} est réfutée alors que ses prémisses sont soutenues : "
                    + ", ".join(premises)
                )
            elif unresolved:
                kind = "premisse_fausse"
                statement = (
                    f"{claim['id']} est réfutée : au moins une prémisse est fausse parmi "
                    + ", ".join(unresolved)
                )
            else:
                continue
            qid = f"q-{kind}-{claim['id']}"
            self.db.execute(
                "INSERT INTO questions (id, claim_id, kind, statement, open) VALUES (?, ?, ?, ?, 1) "
                "ON CONFLICT(id) DO UPDATE SET statement = excluded.statement, open = 1",
                (qid, claim["id"], kind, statement),
            )

    def check(self) -> list[Finding]:
        findings: list[Finding] = []
        artifacts = self.db.execute("SELECT digest, size FROM artifacts").fetchall()
        for artifact in artifacts:
            path = self._object_path(artifact["digest"])
            if not path.is_file():
                findings.append(Finding("artefact_manquant", artifact["digest"]))
                continue
            data = path.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            if digest != artifact["digest"]:
                findings.append(
                    Finding("empreinte", f"{artifact['digest']} != {digest}")
                )
            elif len(data) != artifact["size"]:
                findings.append(Finding("taille", artifact["digest"]))

        claims = self.db.execute("SELECT * FROM claims").fetchall()
        for claim in claims:
            evidence = self.db.execute(
                "SELECT digest FROM claim_evidence WHERE claim_id = ?",
                (claim["id"],),
            ).fetchall()
            if claim["state"] == "soutenue" and not evidence:
                findings.append(Finding("soutien_sans_preuve", claim["id"]))
            if claim["state"] == "soutenue" and not self._has_standing_support(claim["id"]):
                findings.append(Finding("soutien_premisse", claim["id"]))
            if claim["local_score"] is not None and not claim["score_protocol"]:
                findings.append(Finding("score_sans_protocole", claim["id"]))
            just_ids = self._justification_ids(claim["id"])
            if just_ids and claim["state"] != "refutee":
                live = any(self._live_justification(just_id) for just_id in just_ids)
                if not live and claim["state"] != "suspendue":
                    findings.append(Finding("propagation_absente", claim["id"]))
                if live and claim["state"] == "suspendue":
                    findings.append(Finding("suspension_injustifiee", claim["id"]))
            for just_id in just_ids:
                arts = self.db.execute(
                    "SELECT digest FROM justification_artifacts WHERE justification_id = ?",
                    (just_id,),
                ).fetchall()
                for art in arts:
                    known = self.db.execute(
                        "SELECT digest FROM artifacts WHERE digest = ?",
                        (art["digest"],),
                    ).fetchone()
                    if known is None:
                        findings.append(
                            Finding("preuve_inconnue", f"{just_id} {art['digest']}")
                        )
        return findings

    def status(self) -> dict:
        claims = [
            dict(row)
            for row in self.db.execute(
                "SELECT id, kind, state, evidence_level, statement FROM claims ORDER BY id"
            )
        ]
        questions = [
            dict(row)
            for row in self.db.execute(
                "SELECT id, kind, statement FROM questions WHERE open = 1 ORDER BY id"
            )
        ]
        return {"claims": claims, "questions": questions}

    def events(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT seq, at, kind, payload FROM events ORDER BY seq"
        ).fetchall()
        return [
            {
                "seq": row["seq"],
                "at": row["at"],
                "kind": row["kind"],
                "payload": json.loads(row["payload"]),
            }
            for row in rows
        ]
