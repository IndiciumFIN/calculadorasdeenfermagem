"""Submissão de WO pelo Kernel para atividades sobre pasta do Drive.

O Kernel não cria política. Ele compara o pedido com contratos já
versionados. Sem autorização explícita, a WO sai BLOQUEADA (exit 2)
e nenhum arquivo é obtido nem atomizado.
"""
from __future__ import annotations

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
ROOTS_RELATIVE = "config/drive_inventory_roots_20261016.json"
POLICY_GLOBS = (
    ROOTS_RELATIVE,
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
    return sorted({path.resolve() for path in files if path.is_file()})


def _folder_mentioned(files: list[Path], folder_id: str) -> bool:
    for path in files:
        if folder_id in path.read_text(encoding="utf-8"):
            return True
    return False


def _credential_present(env: Mapping[str, str]) -> bool:
    return bool(env.get("GDRIVE_SA_KEY") or env.get("DRIVE_ACCESS_TOKEN"))


def _policy_ids(files: list[Path]) -> list[str]:
    ids: list[str] = []
    for path in files:
        if path.parent.name != "policies":
            continue
        identifier = _load_json(path).get("id")
        if isinstance(identifier, str) and identifier:
            ids.append(identifier)
    return sorted(ids)


def kernel_runtime_status() -> dict[str, Any]:
    """Tenta iniciar o Kernel. Falha de runtime bloqueia a atividade."""
    try:
        from kernel.core import Kernel

        Kernel()
        return {"ok": True, "error": None}
    except Exception as exc:  # fail-closed: qualquer falha impede execução
        return {"ok": False, "error": type(exc).__name__}


def decide_activity(
    *,
    folder_id: str,
    activity: str,
    roots_doc: Mapping[str, Any],
    policy_ids: list[str],
    folder_in_policy: bool,
    credential_present: bool,
    kernel_runtime_ok: bool,
) -> dict[str, Any]:
    """Decide uma atividade contra as políticas versionadas."""
    if activity not in ACTIVITIES:
        raise ValueError(f"atividade fora do contrato: {activity}")
    if not FOLDER_ID_RE.fullmatch(folder_id):
        raise ValueError("folder_id fora do contrato")

    root_ids = [
        item.get("id")
        for item in roots_doc.get("roots") or []
        if isinstance(item, dict)
    ]
    restrictions = [
        item for item in roots_doc.get("restrictions") or [] if isinstance(item, str)
    ]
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
    if activity == "atomizar" and not folder_in_policy:
        motivos.append("SOURCE_POLICY_UNRESOLVED")
    if not kernel_runtime_ok:
        motivos.append("KERNEL_RUNTIME_UNAVAILABLE")
    if (
        not folder_in_policy
        or scope == "registered_roots_metadata_only"
        or folder_id not in root_ids
        or not kernel_runtime_ok
    ):
        motivos.append("NO_ALLOW_POLICY")

    motivos = sorted(set(motivos))
    blocked = bool(motivos)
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
        "authorized_by": None if blocked else "kernel",
        "rationale": (
            "Kernel recusou a atividade. A pasta não está autorizada pelas "
            "políticas versionadas para obter bytes ou atomizar conteúdo."
            if blocked
            else "Kernel autorizou a atividade contra as políticas versionadas."
        ),
        "motivos": motivos,
        "kernel_policy_ids": policy_ids,
        "drive_scope": scope,
        "drive_restrictions": sorted(restrictions),
        "credential_present": credential_present,
        "kernel_runtime_ok": kernel_runtime_ok,
        "files_downloaded": 0,
        "atoms_written": 0,
        "exit_code": 2 if blocked else 0,
        "conditions": [
            "Execução somente com WO autorizada pelo Kernel",
            "Pasta precisa constar de config/drive_inventory_roots_20261016.json",
            "Escopo atual não adquire bytes nem promove canônico",
            "Credencial GDRIVE_SA_KEY ou DRIVE_ACCESS_TOKEN obrigatória para inventário",
            "Kernel precisa iniciar e validar as políticas antes de obter ou atomizar",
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
            prev_cmp = {key: value for key, value in previous.items() if key != "timestamp"}
            if prev_cmp == doc:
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
    public_access_probe: Mapping[str, Any] | None = None,
    kernel_runtime: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Submete uma WO por atividade. Não baixa e não atomiza."""
    if not FOLDER_ID_RE.fullmatch(folder_id):
        raise ValueError("folder_id fora do contrato")
    unknown = [item for item in activities if item not in ACTIVITIES]
    if unknown or not activities:
        raise ValueError("atividades vazias ou fora do contrato")

    env = env if env is not None else os.environ
    roots_doc = _load_json(root / ROOTS_RELATIVE)
    files = _policy_files(root)
    policy_ids = _policy_ids(files)
    folder_known = _folder_mentioned(files, folder_id)
    credential = _credential_present(env)
    runtime = dict(kernel_runtime) if kernel_runtime is not None else kernel_runtime_status()
    kernel_ok = bool(runtime.get("ok"))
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
            kernel_runtime_ok=kernel_ok,
        )
        doc["evidence_reference"] = f"evidence/CE-WO-DRIVE-{folder_id}/decision.json"
        path = output_dir / f"autorizacao_{doc['wo_id']}.json"
        stored = _write_stable(path, doc, issued_at)
        decisions.append(stored)

    blocked = any(item.get("status") == "BLOQUEADO" for item in decisions)
    evidence = {
        "schema": "CE-WO-KERNEL-DECISION-1.0.0",
        "submitted_by": "kernel",
        "folder_id": folder_id,
        "activities": decisions,
        "files_downloaded": 0,
        "atoms_written": 0,
        "exit_code": 2 if blocked else 0,
        "policies_sha256": _sha256_bytes(b"".join(path.read_bytes() for path in files)),
        "kernel_runtime": runtime,
    }
    if public_access_probe is not None:
        evidence["public_access_probe"] = dict(public_access_probe)

    evidence_path = evidence_dir / "decision.json"
    if evidence_path.exists():
        previous = json.loads(evidence_path.read_text(encoding="utf-8"))
        prev_cmp = (
            {key: value for key, value in previous.items() if key != "timestamp"}
            if isinstance(previous, dict)
            else None
        )
        if prev_cmp == evidence:
            evidence = previous
        else:
            evidence["timestamp"] = (
                str(previous.get("timestamp") or issued_at)
                if isinstance(previous, dict)
                else issued_at
            )
            evidence_path.write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    else:
        evidence["timestamp"] = issued_at
        evidence_path.parent.mkdir(parents=True, exist_ok=True)
        evidence_path.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    return {
        "exit_code": 2 if blocked else 0,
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
