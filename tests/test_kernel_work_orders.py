"""WO de Drive submetida pelo Kernel: fail-closed, sem download e sem átomo."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from packages.cli.kernel_work_order import decide_activity, submit


REPO = Path(__file__).resolve().parents[1]
FOLDER = "1l0x3dQ0DbWwO7N6rfhZ3KdGuKkMnFHXC"


def _isolated_repo() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="ce-wo-"))
    for relative in (
        "config/drive_inventory_roots_20261016.json",
        "contracts/policies",
        "contracts/fontes",
    ):
        source = REPO / relative
        target = tmp / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
    return tmp


class KernelWorkOrderTests(unittest.TestCase):
    def setUp(self):
        self.root = _isolated_repo()
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))

    def test_real_policies_block_download_and_atomize(self):
        result = submit(
            root=self.root,
            folder_id=FOLDER,
            activities=["obter", "atomizar"],
            env={},
            timestamp="2026-12-25T00:43:00+00:00",
            kernel_runtime={"ok": False, "error": "ImportError: validators"},
        )
        self.assertEqual(result["exit_code"], 2)
        self.assertEqual(result["files_downloaded"], 0)
        self.assertEqual(result["atoms_written"], 0)
        self.assertEqual(
            [item["status"] for item in result["work_orders"]],
            ["BLOQUEADO", "BLOQUEADO"],
        )
        obter, atomizar = result["work_orders"]
        self.assertEqual(obter["submitted_by"], "kernel")
        self.assertIsNone(obter["authorized_by"])
        self.assertIn("UNREGISTERED_ROOT", obter["motivos"])
        self.assertIn("MISSING_CREDENTIAL", obter["motivos"])
        self.assertIn("METADATA_ONLY_SCOPE", obter["motivos"])
        self.assertIn("NO_ALLOW_POLICY", obter["motivos"])
        self.assertIn("KERNEL_RUNTIME_UNAVAILABLE", obter["motivos"])
        self.assertIn("NO_CANONICAL_PROMOTION", atomizar["motivos"])
        self.assertIn("SOURCE_POLICY_UNRESOLVED", atomizar["motivos"])
        self.assertNotIn("VIGENTE", json.dumps(result))
        self.assertFalse((self.root / "data/canonical/atoms").exists())
        self.assertFalse((self.root / "data/raw").exists())

    def test_secret_value_is_not_copied_into_the_work_order(self):
        secret = "super-secret-drive-token-value"
        result = submit(
            root=self.root,
            folder_id=FOLDER,
            activities=["obter"],
            env={"DRIVE_ACCESS_TOKEN": secret, "GDRIVE_SA_KEY": secret},
            timestamp="2026-12-25T00:43:00+00:00",
            kernel_runtime={"ok": False, "error": "ImportError: validators"},
        )
        raw = json.dumps(result)
        self.assertNotIn(secret, raw)
        self.assertTrue(result["work_orders"][0]["credential_present"])
        self.assertIn("UNREGISTERED_ROOT", result["work_orders"][0]["motivos"])
        self.assertNotIn("MISSING_CREDENTIAL", result["work_orders"][0]["motivos"])
        self.assertEqual(result["exit_code"], 2)

    def test_same_decision_is_idempotent(self):
        kwargs = dict(
            root=self.root,
            folder_id=FOLDER,
            activities=["obter", "atomizar"],
            env={},
            kernel_runtime={"ok": False, "error": "ImportError: validators"},
        )
        submit(timestamp="2026-12-25T00:43:00+00:00", **kwargs)
        path = self.root / f"data/legado/autorizacao_CE-WO-DRIVE-{FOLDER}-OBTER.json"
        first = path.read_text(encoding="utf-8")
        submit(timestamp="2026-12-25T00:59:00+00:00", **kwargs)
        self.assertEqual(first, path.read_text(encoding="utf-8"))

    def test_rejects_path_like_folder_id(self):
        with self.assertRaises(ValueError):
            decide_activity(
                folder_id="../etc/passwd",
                activity="obter",
                roots_doc={
                    "roots": [],
                    "restrictions": [],
                    "scope": "registered_roots_metadata_only",
                },
                policy_ids=[],
                folder_in_policy=False,
                credential_present=False,
                kernel_runtime_ok=False,
            )


if __name__ == "__main__":
    unittest.main()
