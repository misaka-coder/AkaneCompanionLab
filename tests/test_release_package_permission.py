import json
from pathlib import Path
import tempfile
import tomllib
import unittest

from scripts.build_public_package_supply import PACKAGES, ROOT, apply_release_permission
from scripts.package_release_versions import expected_package_version


class ReleasePermissionTests(unittest.TestCase):
    def test_reviewed_table_matches_versions_and_only_lists_owner_packages(self):
        tag = json.loads((ROOT / "deploy/public-package-supply.json").read_text())["release_tag"]
        policy = json.loads((ROOT / "docs/package_release" / f"{tag}.json").read_text())
        self.assertEqual(policy["release_tag"], tag)
        self.assertEqual({p.name for p in PACKAGES}, set(policy["packages"]))
        for name, (version, commit, permission) in policy["packages"].items():
            self.assertEqual(version, expected_package_version(name))
            self.assertRegex(commit, r"^[0-9a-f]{40}$")
            apache = name in {"memcore-kernel", "promptpack-core", "charpack-core"}
            self.assertEqual(permission, "upstream" if apache else "project-grant")

    def test_scoped_overlay_keeps_copyright_and_upstream_notice(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            meta = p / "pyproject.toml"
            meta.write_text('[project]\nname = "fixture"\nversion = "1.0"\n'
                            'license = "LicenseRef-Proprietary"\nlicense-files = ["LICENSE"]\n')
            (p / "LICENSE").write_bytes(b"Original copyright\r\n")
            (p / "NOTICE").write_bytes(b"Original notice\r\n")
            with self.assertRaisesRegex(ValueError, "version_mismatch"):
                apply_release_permission(p, "fixture", "2.0", "project-grant")
            with self.assertRaisesRegex(ValueError, "permission_unrecognized"):
                apply_release_permission(p, "fixture", "1.0", "upstream")
            label = apply_release_permission(p, "fixture", "1.0", "project-grant")
            pkg = tomllib.loads(meta.read_text())["project"]
            self.assertEqual(pkg["license"], label)
            self.assertEqual(pkg["license-files"], ["LICENSE", "NOTICE"])
            self.assertTrue((p / "LICENSE").read_bytes().endswith(b"Original copyright\r\n"))
            self.assertTrue((p / "NOTICE").read_bytes().endswith(b"Original notice\r\n"))
            self.assertIn(b"no separate commercial", (p / "LICENSE").read_bytes())
