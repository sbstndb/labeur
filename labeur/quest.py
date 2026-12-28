"""Cycle de quête sans modèle. Le processus tient l'horloge et le budget."""

from __future__ import annotations

import json
import os
import subprocess
import time
import tomllib
from pathlib import Path

from labeur.kernel import Kernel, KernelError
from labeur.lean import LeanError, check_proof

RESERVE = 0.30
PROTOCOL_FIELDS = ("prediction", "controles", "regle", "effet_minimum", "commande", "attendu")


class QuestError(Exception):
    """Étape de quête refusée."""


def load_config(path: Path) -> dict:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    if not str(data.get("sujet", "")).strip():
        raise QuestError("sujet absent")
    hours = float(data.get("budget_heures", 0))
    if hours <= 0:
        raise QuestError("budget_heures doit être positif")
    caps = data.get("capacites") or {}
    return {
        "sujet": data["sujet"].strip(),
        "interdits": list(data.get("interdits") or []),
        "budget_s": hours * 3600,
        "reserve_s": hours * 3600 * RESERVE,
        "validation_humaine": list(data.get("validation_humaine") or []),
        "lean": bool(caps.get("lean", False)),
        "replication": bool(caps.get("replication", False)),
        "relecture_aveugle": bool(caps.get("relecture_aveugle", False)),
    }


class Quest:
    def __init__(self, home: Path, config: dict):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.config = config
        self.kernel = Kernel(self.home)
        self.state_path = self.home / "quest.json"
        if self.state_path.is_file():
            self.state = json.loads(self.state_path.read_text())
        else:
            self.state = {
                "phase": "cadrage",
                "branche": None,
                "protocoles": {},
                "recits": {},
                "spent_exploration_s": 0.0,
                "spent_reserve_s": 0.0,
                "started": time.time(),
                "cadrage_accepte": "cadrage" not in config["validation_humaine"],
            }
            self._save()

    def close(self) -> None:
        self.kernel.close()

    def _save(self) -> None:
        self.state_path.write_text(json.dumps(self.state, indent=2, ensure_ascii=False) + "\n")

    def _charge(self, bucket: str, seconds: float) -> None:
        if seconds < 0:
            raise QuestError("durée négative")
        if bucket == "exploration":
            limit = self.config["budget_s"] - self.config["reserve_s"]
            if self.state["spent_exploration_s"] + seconds > limit:
                raise QuestError("budget d'exploration épuisé : la réserve d'audit reste intacte")
            self.state["spent_exploration_s"] += seconds
        else:
            if self.state["spent_reserve_s"] + seconds > self.config["reserve_s"]:
                raise QuestError("réserve d'audit et de réplication épuisée")
            self.state["spent_reserve_s"] += seconds
        self._save()

    def accept_framing(self) -> None:
        self.state["cadrage_accepte"] = True
        self._save()

    def frame(self, claims: list[dict]) -> list[str]:
        if self.state["phase"] != "cadrage":
            raise QuestError("le cadrage est déjà fait")
        ids = []
        for claim in claims:
            statement = claim["statement"]
            for forbidden in self.config["interdits"]:
                if forbidden and forbidden in statement:
                    raise QuestError(f"sujet interdit : {forbidden}")
            ids.append(self.kernel.add_claim(statement, claim.get("kind", "conjecture")))
        self.state["phase"] = "choix"
        self._save()
        return ids

    def choose(self, claim_id: str) -> None:
        if not self.state["cadrage_accepte"]:
            raise QuestError("le cadrage attend une validation humaine")
        self.kernel._claim(claim_id)
        self.state["branche"] = claim_id
        self.state["phase"] = "exploration"
        self._save()

    def explore(self, claim_id: str, artifact: Path, narrative: str, seconds: float = 1) -> str:
        if claim_id != self.state["branche"]:
            raise QuestError("l'exploration porte sur la branche choisie")
        if claim_id in self.state["protocoles"]:
            raise QuestError("le protocole est gelé : l'exploration ne le modifie plus")
        self._charge("exploration", seconds)
        digest = self.kernel.put_artifact(artifact)
        self.kernel.mark(claim_id, "en_test")
        self.state["recits"][claim_id] = narrative
        self._save()
        return digest

    def freeze(self, claim_id: str, protocol: dict) -> str:
        missing = [field for field in PROTOCOL_FIELDS if field not in protocol]
        if missing:
            raise QuestError("protocole incomplet : " + ", ".join(missing))
        if not isinstance(protocol["commande"], list) or not protocol["commande"]:
            raise QuestError("la commande du protocole doit être une liste")
        path = self.home / f"protocole-{claim_id}.json"
        path.write_text(json.dumps(protocol, indent=2, ensure_ascii=False) + "\n")
        digest = self.kernel.put_artifact(path)
        proto_id = self.kernel.add_claim(protocol["prediction"], "protocole")
        self.kernel.add_justification(claim_id, [proto_id], [digest], "protocole gelé")
        self.state["protocoles"][claim_id] = {"id": proto_id, "digest": digest, "spec": protocol}
        self.state["phase"] = "confirmation"
        self._save()
        return proto_id

    def confirm(self, claim_id: str, cwd: Path, seconds: float = 1, vm: str | None = None) -> dict:
        proto = self._protocol(claim_id)
        self._charge("reserve", seconds)
        measured = self._measure(proto["spec"]["commande"], cwd, vm)
        digest = self._record(claim_id, "confirmation", measured)
        self._decide(claim_id, proto["spec"], measured, digest, "confirmee")
        self.state["phase"] = "audit"
        self._save()
        return measured

    def audit(self, claim_id: str, cwd: Path, seconds: float = 1, vm: str | None = None) -> dict:
        proto = self._protocol(claim_id)
        self._charge("reserve", seconds)
        findings = self.kernel.check()
        if findings:
            raise QuestError("archive incohérente : " + ", ".join(f.code for f in findings))
        measured = self._measure(proto["spec"]["commande"], cwd, vm)
        digest = self._record(claim_id, "audit", measured)
        claim = self.kernel._claim(claim_id)
        if claim["state"] == "soutenue" and not self._agrees(proto["spec"], measured):
            self.kernel.refute(claim_id, [digest])
        self.state["phase"] = "replication" if self.config["replication"] else "propagation"
        self._save()
        return measured

    def replicate(self, claim_id: str, cwd: Path, seconds: float = 1, vm: str | None = None) -> dict:
        if not self.config["replication"]:
            raise QuestError("la réplication est désactivée")
        proto = self._protocol(claim_id)
        self._charge("reserve", seconds)
        # Le réplicateur ne reçoit que le protocole.
        measured = self._measure(proto["spec"]["commande"], cwd, vm)
        digest = self._record(claim_id, "replication", measured)
        claim = self.kernel._claim(claim_id)
        if claim["state"] != "soutenue":
            raise QuestError("seule une affirmation soutenue se réplique")
        if not self._agrees(proto["spec"], measured):
            self.kernel.mark(claim_id, "non_concluante")
        else:
            self.kernel.db.execute(
                "UPDATE claims SET evidence_level = 'repliquee' WHERE id = ?",
                (claim_id,),
            )
            self.kernel._event("replication", {"claim": claim_id, "digest": digest})
            self.kernel.db.commit()
        self.state["phase"] = "propagation"
        self._save()
        return measured

    def accept_theorem(self, claim_id: str, proof: Path) -> dict:
        if not self.config["lean"]:
            raise QuestError("Lean est désactivé")
        claim = self.kernel._claim(claim_id)
        if claim["kind"] != "theoreme":
            raise QuestError("seule une affirmation de type theoreme passe par Lean")
        try:
            report = check_proof(proof)
        except LeanError as exc:
            raise QuestError(str(exc)) from exc
        digest = self.kernel.put_artifact(proof)
        report_path = self.home / f"lean-{claim_id}.json"
        report_path.write_text(json.dumps(report, indent=2) + "\n")
        report_digest = self.kernel.put_artifact(report_path)
        self.kernel.support(claim_id, [digest, report_digest], "confirmee")
        return report

    def view(self, role: str) -> dict:
        claims = [dict(row) for row in self.kernel.db.execute("SELECT * FROM claims ORDER BY id")]
        if role == "directeur":
            return {
                "claims": claims,
                "budget": {
                    "exploration_restant_s": self.config["budget_s"] - self.config["reserve_s"] - self.state["spent_exploration_s"],
                    "reserve_restant_s": self.config["reserve_s"] - self.state["spent_reserve_s"],
                },
            }
        if role == "chercheur":
            branch = self.state["branche"]
            visible = []
            for claim in claims:
                if claim["id"] == branch or claim["state"] in ("refutee", "suspendue", "non_concluante"):
                    visible.append({
                        "id": claim["id"],
                        "statement": claim["statement"],
                        "state": claim["state"],
                    })
            return {"branche": branch, "claims": visible}
        if role == "auditeur":
            branch = self.state["branche"]
            proto = self.state["protocoles"].get(branch or "")
            evidence = []
            if branch:
                evidence = [
                    row["digest"]
                    for row in self.kernel.db.execute(
                        "SELECT digest FROM claim_evidence WHERE claim_id = ?", (branch,)
                    )
                ]
            claim = next((c for c in claims if c["id"] == branch), None)
            return {
                "claim": None if claim is None else {"id": claim["id"], "statement": claim["statement"]},
                "protocole": None if proto is None else proto["spec"],
                "artefacts": evidence,
            }
        if role == "replicateur":
            branch = self.state["branche"]
            proto = self.state["protocoles"].get(branch or "")
            return {"protocole": None if proto is None else proto["spec"]}
        if role == "relecteur":
            if not self.config["relecture_aveugle"]:
                raise QuestError("la relecture aveugle est désactivée")
            evidence = [
                dict(row)
                for row in self.kernel.db.execute("SELECT claim_id, digest FROM claim_evidence")
            ]
            return {
                "questions": [c["statement"] for c in claims if c["kind"] == "question"],
                "enonces": [{"id": c["id"], "statement": c["statement"]} for c in claims],
                "preuves": evidence,
            }
        raise QuestError(f"rôle inconnu : {role}")

    def _protocol(self, claim_id: str) -> dict:
        proto = self.state["protocoles"].get(claim_id)
        if proto is None:
            raise QuestError("aucun protocole gelé")
        return proto

    def _measure(self, command: list[str], cwd: Path, vm: str | None = None) -> dict:
        if vm is None:
            done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=120)
            stdout, stderr, code = done.stdout, done.stderr, done.returncode
        else:
            stdout, stderr, code = self._measure_in_vm(command, cwd, vm)
        if code:
            raise QuestError(stderr.strip() or f"commande échouée ({code})")
        try:
            measured = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise QuestError("la commande doit écrire un objet JSON") from exc
        if "valeur" not in measured:
            raise QuestError("la mesure doit contenir valeur")
        return measured

    def _measure_in_vm(self, command: list[str], cwd: Path, name: str) -> tuple[str, str, int]:
        """Exécute la commande du protocole dans une VM d'audit neuve, puis la détruit."""
        from labeur.vm import VMs

        data = Path(os.environ.get("LABEUR_HOME", "/media/sbstndbs/JEUX/labeur-data"))
        vms = VMs(data)
        try:
            vms.rm(name)
        except Exception:
            pass
        vms.up(name, "audit")
        try:
            for path in sorted(Path(cwd).iterdir()):
                if path.is_file():
                    vms.push(name, path, f"/home/labeur/{path.name}")
            remote = " ".join(command)
            return vms.capture(name, f"cd /home/labeur && {remote}")
        finally:
            vms.rm(name)

    def _agrees(self, spec: dict, measured: dict) -> bool:
        return abs(float(measured["valeur"]) - float(spec["attendu"])) <= float(spec.get("tolerance", 0))

    def _record(self, claim_id: str, label: str, measured: dict) -> str:
        path = self.home / f"{label}-{claim_id}.json"
        path.write_text(json.dumps(measured, indent=2) + "\n")
        return self.kernel.put_artifact(path)

    def _decide(self, claim_id: str, spec: dict, measured: dict, digest: str, level: str) -> None:
        proto_id = self.state["protocoles"][claim_id]["id"]
        self.kernel.support(proto_id, [digest], level)
        if self._agrees(spec, measured):
            self.kernel.support(claim_id, [digest], level)
        else:
            self.kernel.refute(claim_id, [digest])


def run_script(home: Path, config_path: Path, script_path: Path, work: Path, vm: bool = False) -> dict:
    quest = Quest(home, load_config(config_path))
    guest = "audit" if vm else None
    script = json.loads(Path(script_path).read_text())
    log = []
    try:
        if script.get("accepter_cadrage"):
            quest.accept_framing()
        for step in script["etapes"]:
            op = step["op"]
            if op == "cadrer":
                log.append({"op": op, "ids": quest.frame(step["claims"])})
            elif op == "choisir":
                quest.choose(step["claim"])
            elif op == "explorer":
                quest.explore(step["claim"], work / step["artefact"], step.get("recit", ""), step.get("secondes", 1))
            elif op == "geler":
                quest.freeze(step["claim"], step["protocole"])
            elif op == "confirmer":
                log.append({"op": op, "mesure": quest.confirm(step["claim"], work, step.get("secondes", 1), guest)})
            elif op == "auditer":
                log.append({"op": op, "mesure": quest.audit(step["claim"], work, step.get("secondes", 1), guest)})
            elif op == "repliquer":
                log.append({"op": op, "mesure": quest.replicate(step["claim"], work, step.get("secondes", 1), guest)})
            elif op == "theoreme":
                quest.accept_theorem(step["claim"], work / step["preuve"])
            else:
                raise QuestError(f"étape inconnue : {op}")
        quest.kernel.propagate()
        findings = quest.kernel.check()
        return {"journal": log, "etat": quest.kernel.status(), "erreurs": [f.code for f in findings]}
    finally:
        quest.close()
