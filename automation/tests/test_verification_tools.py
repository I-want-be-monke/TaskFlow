import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from package_verified import create_archive, distribution_files, permitted
from verify_local import audit_problem


class AuditReportTests(unittest.TestCase):
    def test_error_in_problems_is_never_a_clean_audit(self):
        self.assertIsNotNone(audit_problem({"problems": [{"level": "error", "text": "Restore failed"}]}))

    def test_empty_report_is_not_a_clean_audit(self):
        self.assertIsNotNone(audit_problem({"version": 1, "projects": []}))

    def test_transitive_vulnerability_is_rejected(self):
        report = {"projects": [{"frameworks": [{"transitivePackages": [
            {"id": "example", "vulnerabilities": [{"severity": "High"}]}]}]}]}
        self.assertIsNotNone(audit_problem(report))

    def test_clean_report_with_real_project_is_accepted(self):
        self.assertIsNone(audit_problem({"projects": [{"frameworks": [{"framework": "net10.0"}]}]}))


class PackageTests(unittest.TestCase):
    def test_excludes_credentials_caches_and_backup_copies_case_insensitively(self):
        for value in ("BIN/a.dll", "OBJ/a.json", ".ENV", "x.PFX",
                      "scripts/demo.py.before-live.bak", "scripts/demo.orig", ".GIT/config",
                      "kubernetes/SECRETS.yaml", "verification/helper.ps1", "TestResults/a.trx", "node_modules/a.js"):
            with self.subTest(path=value):
                self.assertFalse(permitted(Path(value)))
        self.assertTrue(permitted(Path(".env.compose.example")))
        self.assertTrue(permitted(Path("scripts/Defense-strategies.ps1")))

    def test_zip_contains_complete_fresh_manifest_and_no_generated_residue(self):
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp)/"TaskFlow"
            (stage/"verification").mkdir(parents=True)
            (stage/"bin").mkdir()
            (stage/"README.md").write_text("проверка", encoding="utf-8")
            (stage/"bin/private.dll").write_bytes(b"not a deliverable")
            (stage/"verification/package-manifest.json").write_text("stale", encoding="utf-8")
            target = Path(temp)/"deliverable.zip"
            self.assertEqual(2, create_archive(stage, target))
            with zipfile.ZipFile(target) as archive:
                self.assertEqual({"TaskFlow/README.md", "TaskFlow/verification/package-manifest.json"}, set(archive.namelist()))
                manifest = json.loads(archive.read("TaskFlow/verification/package-manifest.json"))
                self.assertEqual(1, len(manifest))
                payload = archive.read("TaskFlow/README.md")
                self.assertEqual(hashlib.sha256(payload).hexdigest(), manifest[0]["sha256"])
                self.assertEqual(len(payload), manifest[0]["bytes"])

    def test_existing_archive_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp)/"TaskFlow"
            stage.mkdir()
            target = Path(temp)/"existing.zip"
            target.write_bytes(b"original user artifact")
            with self.assertRaises(FileExistsError):
                create_archive(stage, target)
            self.assertEqual(b"original user artifact", target.read_bytes())

    def test_generated_directory_is_pruned_before_enumerating_payloads(self):
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp)
            (stage/"obj").mkdir()
            (stage/"obj/excluded.txt").write_text("generated", encoding="utf-8")
            (stage/"source.cs").write_text("// source", encoding="utf-8")
            self.assertEqual([stage/"source.cs"], distribution_files(stage))


if __name__ == "__main__":
    unittest.main()
