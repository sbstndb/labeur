"""Interface en ligne de commande du noyau."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from labeur.gpu import GpuError, GpuQueue
from labeur.quest import QuestError, run_script
from labeur.kernel import Kernel, KernelError
from labeur.vm import ROLES, VMError, VMs, gpu_free_mib

DEFAULT_HOME = Path("/media/sbstndbs/JEUX/labeur-data")

STATE_LABEL = {
    "ouverte": "ouverte",
    "en_test": "en test",
    "soutenue": "soutenue",
    "refutee": "réfutée",
    "non_concluante": "non concluante",
    "suspendue": "suspendue",
}


def default_home() -> Path:
    env = os.environ.get("LABEUR_HOME")
    if env:
        return Path(env)
    return DEFAULT_HOME


def _print_status(kernel: Kernel) -> None:
    status = kernel.status()
    if not status["claims"]:
        print("aucune affirmation")
    for claim in status["claims"]:
        label = STATE_LABEL.get(claim["state"], claim["state"])
        print(f"{claim['id']}  {label:16}  {claim['evidence_level']:12}  {claim['statement']}")
    for question in status["questions"]:
        print(f"question  {question['id']}  {question['statement']}")


def run_demo(home: Path) -> int:
    kernel = Kernel(home)
    try:
        evidence = home / "demo-preuve.txt"
        evidence.write_text("mesure scellée\n", encoding="utf-8")
        digest = kernel.put_artifact(evidence)
        h1 = kernel.add_claim("ce format réduit l'erreur d'accumulation")
        h2 = kernel.add_claim("le gain survit après le coût de conversion")
        h3 = kernel.add_claim("une autre piste, seulement raffinée depuis H1")
        kernel.add_justification(h2, [h1], [digest], "H2 dépend de H1")
        kernel.add_link(h1, h3, "raffine")
        kernel.support(h1, [digest])
        kernel.support(h2, [digest])
        kernel.support(h3, [digest])
        print("avant réfutation")
        _print_status(kernel)
        kernel.refute(h1, [digest])
        print("après réfutation de", h1)
        _print_status(kernel)
        findings = kernel.check()
        if findings:
            for finding in findings:
                print(f"erreur  {finding.code}  {finding.detail}")
            return 1
        states = {claim["id"]: claim["state"] for claim in kernel.status()["claims"]}
        if states[h2] != "suspendue" or states[h3] != "soutenue":
            print("la démo n'a pas produit la propagation attendue")
            return 1
        print("H2 est suspendue. H3, seulement raffinée, reste soutenue.")
        return 0
    finally:
        kernel.close()


def _add_vm_parser(sub) -> None:
    vm = sub.add_parser("vm", help="VM jetables").add_subparsers(dest="vm_cmd", required=True)
    vm.add_parser("list")
    up = vm.add_parser("up")
    up.add_argument("name")
    up.add_argument("--role", choices=ROLES, default="cpu")
    up.add_argument("--cpus", type=int, default=4)
    up.add_argument("--memory", type=int, default=4096, help="Mio")
    up.add_argument("--internet", action="store_true", help="VM cpu seulement")
    for cmd in ("down", "rm", "ssh"):
        vm.add_parser(cmd).add_argument("name")
    ex = vm.add_parser("exec")
    ex.add_argument("name")
    ex.add_argument("command")
    for cmd in ("push", "pull"):
        cp = vm.add_parser(cmd)
        cp.add_argument("name")
        cp.add_argument("src")
        cp.add_argument("dst")


def _run_vm(args: argparse.Namespace, home: Path) -> int:
    vms = VMs(home)
    try:
        if args.vm_cmd == "list":
            for vm in vms.list():
                state = "active" if vm["running"] else "arrêtée"
                print(f"{vm['name']:20}  {vm['role']:6}  {state:8}  ssh 127.0.0.1:{vm['port']}")
        elif args.vm_cmd == "up":
            meta = vms.up(args.name, args.role, args.cpus, args.memory, args.internet)
            print(f"{meta['name']} prête ({meta['role']})")
        elif args.vm_cmd == "exec":
            return vms.exec(args.name, args.command)
        elif args.vm_cmd == "ssh":
            return vms.shell(args.name)
        elif args.vm_cmd == "push":
            vms.push(args.name, Path(args.src), args.dst)
        elif args.vm_cmd == "pull":
            vms.pull(args.name, args.src, Path(args.dst))
        elif args.vm_cmd == "down":
            vms.down(args.name)
        elif args.vm_cmd == "rm":
            vms.rm(args.name)
        return 0
    except VMError as exc:
        print(exc, file=sys.stderr)
        return 2


def _add_gpu_parser(sub) -> None:
    gpu = sub.add_parser("gpu", help="file GPU sur l'hôte").add_subparsers(dest="gpu_cmd", required=True)
    gpu.add_parser("status")
    gpu.add_parser("list")
    submit = gpu.add_parser("submit")
    submit.add_argument("dossier", type=Path)
    submit.add_argument("--name")
    gpu.add_parser("run")


def _run_gpu(args: argparse.Namespace, home: Path) -> int:
    queue = GpuQueue(home)
    try:
        if args.gpu_cmd == "status":
            print(f"VRAM libre : {gpu_free_mib()} Mio")
            return 0
        if args.gpu_cmd == "list":
            for job in queue.list():
                print(f"{job['name']:20}  {job['state']:8}  vram {job['vram_mio']} Mio")
            return 0
        if args.gpu_cmd == "submit":
            print(queue.submit(args.dossier, args.name))
            return 0
        if args.gpu_cmd == "run":
            done = queue.run_next()
            if done is None:
                print("file vide")
                return 0
            print(f"{done['name']}  {done['state']}  code {done['code']}")
            return 0 if done["code"] == 0 else 1
        return 2
    except GpuError as exc:
        print(exc, file=sys.stderr)
        return 2


def _add_quest_parser(sub) -> None:
    quest = sub.add_parser("quest", help="cycle sans modèle").add_subparsers(dest="quest_cmd", required=True)
    run = quest.add_parser("run")
    run.add_argument("config", type=Path)
    run.add_argument("script", type=Path)
    run.add_argument("--work", type=Path, required=True)
    run.add_argument("--vm", action="store_true", help="confirmer, auditer et répliquer dans une VM d'audit neuve")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="labeur")
    parser.add_argument("--home", type=Path, default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init")
    sub.add_parser("status")
    sub.add_parser("check")
    sub.add_parser("propagate")
    sub.add_parser("demo")

    claim = sub.add_parser("claim")
    claim.add_argument("statement")
    claim.add_argument("--kind", default="conjecture")

    put = sub.add_parser("put")
    put.add_argument("path", type=Path)

    justify = sub.add_parser("justify")
    justify.add_argument("claim")
    justify.add_argument("--premise", action="append", default=[])
    justify.add_argument("--artifact", action="append", default=[])
    justify.add_argument("--note", default="")

    link = sub.add_parser("link")
    link.add_argument("src")
    link.add_argument("dst")
    link.add_argument("kind")

    support = sub.add_parser("support")
    support.add_argument("claim")
    support.add_argument("--artifact", action="append", required=True)
    support.add_argument("--level", default="exploratoire")

    refute = sub.add_parser("refute")
    refute.add_argument("claim")
    refute.add_argument("--artifact", action="append", required=True)

    _add_vm_parser(sub)
    _add_gpu_parser(sub)
    _add_quest_parser(sub)

    args = parser.parse_args(argv)
    home = args.home or default_home()

    if args.cmd == "vm":
        return _run_vm(args, home)
    if args.cmd == "gpu":
        return _run_gpu(args, home)
    if args.cmd == "quest":
        try:
            result = run_script(home / "quest", args.config, args.script, args.work, vm=args.vm)
        except QuestError as exc:
            print(exc, file=sys.stderr)
            return 2
        print(json.dumps(result["etat"], ensure_ascii=False, indent=2))
        return 1 if result["erreurs"] else 0

    if args.cmd == "demo":
        demo_home = home / "demo"
        if demo_home.exists():
            shutil.rmtree(demo_home)
        return run_demo(demo_home)

    kernel = Kernel(home)
    try:
        if args.cmd == "init":
            print(home)
            return 0
        if args.cmd == "status":
            _print_status(kernel)
            return 0
        if args.cmd == "check":
            findings = kernel.check()
            if not findings:
                print("aucune erreur")
                return 0
            for finding in findings:
                print(f"{finding.code}  {finding.detail}")
            return 1
        if args.cmd == "propagate":
            for change in kernel.propagate():
                print(change)
            return 0
        if args.cmd == "claim":
            print(kernel.add_claim(args.statement, args.kind))
            return 0
        if args.cmd == "put":
            print(kernel.put_artifact(args.path))
            return 0
        if args.cmd == "justify":
            print(kernel.add_justification(args.claim, args.premise, args.artifact, args.note))
            return 0
        if args.cmd == "link":
            kernel.add_link(args.src, args.dst, args.kind)
            return 0
        if args.cmd == "support":
            kernel.support(args.claim, args.artifact, args.level)
            return 0
        if args.cmd == "refute":
            kernel.refute(args.claim, args.artifact)
            return 0
        raise KernelError(f"commande inconnue : {args.cmd}")
    except KernelError as exc:
        print(exc, file=sys.stderr)
        return 2
    finally:
        kernel.close()


if __name__ == "__main__":
    raise SystemExit(main())
