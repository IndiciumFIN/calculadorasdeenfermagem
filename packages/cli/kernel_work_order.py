"""Submissão de WO pelo Kernel para uma pasta do Drive.

O Kernel não baixa, não atomiza e não cria política. Ele só compara o
pedido com os contratos já versionados. Sem raiz registrada, sem
credencial e sem política que autorize a pasta, a WO sai BLOQUEADA
(exit 2) e nenhum arquivo é obtido.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

FOLDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
ACTIVITIES = ("obter", "atomizar")
SCHEMA = "CE-WO-AUTHORIZATION-1.0.0"
POLICY_GLOBS = (
    "config/drive_inventory_roots_20261016.json",
    "contracts/policies/*.json",
    "contracts/fontes/*.json",
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _load_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"contrato inválido: {path}")
    return data


def _policy_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for pattern in POLICY_GLOBS:
        files.extend(root.glob(pattern))
    return sorted({p.resolve() for p in files if p.is_file()})


def _folder_in_policies(files: list[Path], folder_id: str) -> bool:
    for path in files:
        if folder_id in path.read_text(encoding="utf-8"):
            return True
    return False


def _credential_present(env: Mapping[str, str]) -> bool:
    return bool(env.get("GDRIVE_SA_KEY") or env.get("DRIVE_ACCESS_TOKEN"))


def decide_activity(
    *,
    folder_id: str,
    activity: str,
    roots_doc: Mapping[str, Any],
    policy_ids: list[str],
    folder_in_policy: bool,
    credential_present: bool,
) -> dict[str, Any]:
    """Decide uma atividade. Nunca autoriza execução neste módulo."""
    if activity not in ACTIVITIES:
        raise ValueError(f"atividade fora do contrato: {activity}")
    if not FOLDER_ID_RE.fullmatch(folder_id):
        raise ValueError("folder_id fora do contrato")

    root_ids = [item.get("id") for item in roots_doc.get("roots") or [] if isinstance(item, dict)]
    restrictions = [item for item in roots_doc.get("restrictions") or [] if isinstance(item, str)]
    scope = roots_doc.get("scope")
    motivos: list[str] = []

    if folder_id not in root_ids:
        motivos.append("UNREGISTERED_ROOT")
    if not credential_present:
        motivos.append("MISSING_CREDENTIAL")
    if not folder_in_policy:
        motivos.append("FOLDER_ABSENT_FROM_POLICIES")
    if scope == "registered_roots_metadata_only":
        motivos.append("METADATA_ONLY_SCOPE")
    if activity == "atomizar" and "NO_CANONICAL_PROMOTION" in restrictions:
        motivos.append("NO_CANONICAL_PROMOTION")
    if activity == "atomizar":
        motivos.append("SOURCE_POLICY_UNRESOLVED")
    if not folder_in_policy or scope == "registered_roots_metadata_only" or folder_id not in root_ids:
        motivos.append("NO_ALLOW_POLICY")

    motivos = sorted(set(motivos))
    if not motivos:
        motivos = ["NO_ALLOW_POLICY"]

    blocked = True
    wo_id = f"CE-WO-DRIVE-{folder_id}-{activity.upper()}"
    return {
        "schema": SCHEMA,
        "wo_id": wo_id,
        "slug": f"drive_{folder_id}_{activity}",
        "status": "BLOQUEADO" if blocked else "PREAUTHORIZED",
        "estado": "BLOQUEADO" if blocked else "PREAUTHORIZED",
        "tarefa": activity,
        "folder_id": folder_id,
        "submitted_by": "kernel",
        "authorized_by": "kernel",
        "rationale": (
            "Kernel recusou a atividade. A pasta não está nas raízes "
            "registradas, o escopo de Drive é somente metadado e nenhuma "
            "política versionada autoriza obter ou atomizar este id."
        ),
        "motivos": motivos,
        "kernel_policy_ids": policy_ids,
        "drive_scope": scope,
        "drive_restrictions": sorted(restrictions),
        "credential_present": credential_present,
        "files_downloaded": 0,
        "atoms_written": 0,
        "exit_code": 2 if blocked else 0,
        "conditions": [
            "Execução somente com WO autorizada pelo Kernel",
            "Pasta precisa constar de config/drive_inventory_roots_20261016.json",
            "Escopo atual não adquire bytes nem promove canônico",
            "Credencial GDRIVE_SA_KEY ou DRIVE_ACCESS_TOKEN obrigatória para inventário",
        ],
    }


def _stamp(doc: dict[str, Any], timestamp: str) -> dict[str, Any]:
    stamped = dict(doc)
    stamped["timestamp"] = timestamp
    return stamped


def _write_stable(path: Path, doc: dict[str, Any], timestamp: str) -> dict[str, Any]:
    """Grava a WO. Reavaliação com os mesmos motivos preserva o timestamp."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(previous, dict):
            prev_cmp = {k: v for k, v in previous.items() if k != "timestamp"}
            new_cmp = dict(doc)
            if prev_cmp == new_cmp:
                return previous
            timestamp = str(previous.get("timestamp") or timestamp)
    final = _stamp(doc, timestamp)
    path.write_text(json.dumps(final, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return final


def submit(
    *,
    root: Path,
    folder_id: str,
    activities: list[str],
    env: Mapping[str, str] | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Submete uma WO por atividade. Não baixa e não atomiza."""
    if not FOLDER_ID_RE.fullmatch(folder_id):
        raise ValueError("folder_id fora do contrato")
    unknown = [item for item in activities if item not in ACTIVITIES]
    if unknown or not activities:
        raise ValueError("atividades vazias ou fora do contrato")

    env = env if env is not None else os.environ
    roots_path = root / "config/drive_inventory_roots_20261016.json"
    roots_doc = _load_json(roots_path)
    files = _policy_files(root)
    policy_ids = sorted(
        _load_json(path).get("id", "")
        for path in files
        if path.parent.name == "policies"
    )
    policy_ids = [item for item in policy_ids if isinstance(item, str) and item]
    folder_known = _folder_in_policies(files, folder_id)
    credential = _credential_present(env)
    issued_at = timestamp or datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    output_dir = root / "data/legado"
    evidence_dir = root / "evidence" / f"CE-WO-DRIVE-{folder_id}"
    decisions = []
    for activity in activities:
        doc = decide_activity(
            folder_id=folder_id,
            activity=activity,
            roots_doc=roots_doc,
            policy_ids=policy_ids,
            folder_in_policy=folder_known,
            credential_present=credential,
        )
        if doc["files_downloaded"] or doc["atoms_written"] or doc["exit_code"] == 0:
            raise RuntimeError("Kernel não pode autorizar obtenção nesta submissão")
        path = output_dir / f"autorizacao_{doc['wo_id']}.json"
        doc["evidence_reference"] = (
            f"evidence/CE-WO-DRIVE-{folder_id}/decision.json"
        )
        stored = _write_stable(path, doc, issued_at)
        decisions.append(stored)

    evidence = {
        "schema": "CE-WO-KERNEL-DECISION-1.0.0",
        "submitted_by": "kernel",
        "folder_id": folder_id,
        "activities": decisions,
        "files_downloaded": 0,
        "atoms_written": 0,
        "exit_code": 2,
        "policies_sha256": _sha256_bytes(
            b"".join(path.read_bytes() for path in files)
        ),
    }
    evidence_path = evidence_dir / "decision.json"
    if evidence_path.exists():
        previous = json.loads(evidence_path.read_text(encoding="utf-8"))
        prev_cmp = {k: v for k, v in previous.items() if k != "timestamp"} if isinstance(previous, dict) else None
        new_cmp = dict(evidence)
        if prev_cmp == new_cmp:
            evidence = previous
        else:
            evidence["timestamp"] = str(previous.get("timestamp") or issued_at) if isinstance(previous, dict) else issued_at
            evidence_path.write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
    else:
        evidence["timestamp"] = issued_at
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        evidence_path.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    return {
        "exit_code": 2,
        "files_downloaded": 0,
        "atoms_written": 0,
        "work_orders": decisions,
        "evidence": str(evidence_path),
    }


def probe_public_access(folder_id: str, timeout: float = 20) -> dict[str, Any]:
    """HEAD sem seguir redirect. Não grava corpo, cookie nem segredo."""
    import urllib.error
    import urllib.request

    if not FOLDER_ID_RE.fullmatch(folder_id):
        raise ValueError("folder_id fora do contrato")

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect)

    def head(url: str) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            method="HEAD",
            headers={"User-Agent": "CE-Kernel/1.0", "Accept": "application/json"},
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                return {"status": response.status, "login_redirect": False}
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location") if exc.headers else None
            host = urlparse(location).hostname if location else None
            return {
                "status": exc.code,
                "login_redirect": host == "accounts.google.com",
            }

    return {
        "folder": head(f"https://drive.google.com/drive/folders/{folder_id}"),
        "embed": head(f"https://drive.google.com/embeddedfolderview?id={folder_id}"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Kernel submete WO e recusa execução sem política.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--folder-id", required=True)
    parser.add_argument("--activity", action="append", dest="activities", required=True)
    parser.add_argument("--probe", action="store_true")
    args = parser.parse_args(argv)
    if args.probe:
        observed = probe_public_access(args.folder_id)
        print(json.dumps({"public_access_probe": observed}, ensure_ascii=False))
    result = submit(root=args.root, folder_id=args.folder_id, activities=args.activities)
    print(json.dumps({
        "exit_code": result["exit_code"],
        "files_downloaded": result["files_downloaded"],
        "atoms_written": result["atoms_written"],
        "work_orders": [item["wo_id"] for item in result["work_orders"]],
        "statuses": [item["status"] for item in result["work_orders"]],
    }, ensure_ascii=False))
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
