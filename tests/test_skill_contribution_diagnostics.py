from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from companion_v01.skills.contracts import ContributedSkillRoot
from companion_v01.skills.registry import SkillRegistry


SOURCE_FAILURE = {
    "name": "",
    "source": "plugin",
    "reason": "skill_contribution_source_failed",
    "fallback": "ignored",
}


def _write_skill(root: Path, name: str) -> Path:
    package = root / name
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Routing for {name}.\n"
        "metadata:\n  required_tools: [run_command]\n---\nPrivate instruction body.\n",
        encoding="utf-8",
    )
    (package / "reference.txt").write_text("reference body", encoding="utf-8")
    return package


class SkillContributionDiagnosticsTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plugin_root = _write_skill(self.root / "plugin-generation", "demo")
        self.contribution = ContributedSkillRoot(
            source="plugin:example", root=self.plugin_root, mount_name="plugin_skill_example_1"
        )
        self.provider = Mock(return_value=(self.contribution,))
        self.registry = self._registry(self.provider)

    def _registry(self, provider: Mock | None) -> SkillRegistry:
        return SkillRegistry(
            bundled_root=self.root / "bundled",
            managed_root=self.root / "managed",
            execution_workspace_root=self.root / "execution",
            contributed_roots_provider=provider,
        )

    def _once(self, action):
        self.provider.reset_mock()
        result = action()
        self.provider.assert_called_once_with()
        return result

    def test_absent_and_successful_empty_provider_have_no_diagnostic_noise(self) -> None:
        absent = self._registry(None)
        self.provider.return_value = ()
        empty = self._once(self.registry.snapshot)
        self.assertEqual(empty, absent.snapshot())
        self.assertEqual(empty.diagnostics, ())
        self.assertEqual(self._once(self.registry.prompt_catalog), absent.prompt_catalog())
        self.assertNotIn("诊断", self._once(self.registry.prompt_catalog))
        self.assertEqual(self._once(lambda: self.registry.load("demo")).status, "not_found")

    def test_failure_has_only_fixed_redacted_diagnostic_and_safe_prompt(self) -> None:
        secret = f"credential=PRIVATE-SECRET; path={self.plugin_root}; Private instruction body."
        self.provider.side_effect = RuntimeError(secret)
        failed = self._once(self.registry.snapshot)
        self.assertEqual(failed.entries, ())
        self.assertEqual(failed.diagnostics, (SOURCE_FAILURE,))
        prompt = self._once(self.registry.prompt_catalog)
        self.assertIn("贡献来源暂不可用", prompt)
        self.assertNotIn("无效更新", prompt)
        for forbidden in (secret, "PRIVATE-SECRET", str(self.plugin_root), "Private instruction body", "RuntimeError"):
            self.assertNotIn(forbidden, repr(failed.diagnostics) + prompt)

    def test_successful_empty_after_failure_clears_diagnostics_without_catalog_revision_change(self) -> None:
        self.provider.side_effect = RuntimeError("private failure")
        failed = self._once(self.registry.snapshot)
        self.assertEqual(failed.diagnostics, (SOURCE_FAILURE,))
        self.provider.side_effect = None
        self.provider.return_value = ()
        empty = self._once(self.registry.snapshot)
        self.assertEqual(empty.entries, ())
        self.assertEqual(empty.diagnostics, ())
        self.assertEqual(empty.catalog_revision, failed.catalog_revision)
        self.assertEqual(failed.diagnostics, (SOURCE_FAILURE,))
        self.assertNotIn("贡献来源暂不可用", self._once(self.registry.prompt_catalog))

    def test_failure_revokes_last_good_for_instruction_and_resource_load_then_recovers(self) -> None:
        original = self._once(self.registry.snapshot)
        self.assertEqual(original.by_name()["demo"].source, "plugin:example")
        self.assertEqual(self._once(lambda: self.registry.load("demo")).status, "loaded")
        self.assertEqual(self._once(lambda: self.registry.load("demo", resource="reference.txt")).content, "reference body")
        self.provider.side_effect = RuntimeError("private failure")
        failed = self._once(self.registry.snapshot)
        self.assertEqual(failed.diagnostics, (SOURCE_FAILURE,))
        self.assertNotIn("demo", failed.by_name())
        self.assertNotEqual(original.catalog_revision, failed.catalog_revision)
        for _ in range(2):
            for resource in ("", "reference.txt"):
                result = self._once(lambda: self.registry.load("demo", resource=resource))
                self.assertEqual(result.status, "not_found")
                self.assertEqual(result.content, "")
            self.assertNotIn(self.contribution.mount_name, self._once(self.registry.mount_paths))
        self.provider.side_effect = None
        recovered = self._once(self.registry.snapshot)
        self.assertEqual(recovered.diagnostics, ())
        self.assertEqual(recovered.catalog_revision, original.catalog_revision)
        loaded = self._once(lambda: self.registry.load("demo"))
        self.assertEqual(loaded.execution_cwd, "alias:plugin_skill_example_1")
        self.assertEqual(loaded.execution_path, "SKILL.md")

    def test_lazy_provider_failure_discards_partial_roots_without_second_call(self) -> None:
        self._once(self.registry.snapshot)

        def partial():
            yield self.contribution
            raise OSError("private lazy failure")

        self.provider.side_effect = partial
        failed = self._once(self.registry.snapshot)
        self.assertEqual(failed.entries, ())
        self.assertEqual(failed.diagnostics, (SOURCE_FAILURE,))
        self.assertEqual(self._once(lambda: self.registry.load("demo")).status, "not_found")
        self.assertNotIn(self.contribution.mount_name, self._once(self.registry.mount_paths))

    def test_revocation_is_not_source_failure_and_removes_mount_and_last_good(self) -> None:
        self.assertEqual(self._once(lambda: self.registry.load("demo")).status, "loaded")
        self.provider.return_value = ()
        revoked = self._once(self.registry.snapshot)
        self.assertEqual(revoked.entries, ())
        self.assertEqual(revoked.diagnostics, ())
        self.assertNotIn(self.contribution.mount_name, self._once(self.registry.mount_paths))
        for resource in ("", "reference.txt"):
            self.assertEqual(self._once(lambda: self.registry.load("demo", resource=resource)).status, "not_found")
        self.provider.return_value = (self.contribution,)
        self.assertEqual(self._once(lambda: self.registry.load("demo")).status, "loaded")

    def test_permission_checks_keep_existing_active_fallback_but_cannot_restore_revoked_entry(self) -> None:
        self._once(self.registry.snapshot)
        original_read = Path.read_bytes

        def denied(path: Path) -> bytes:
            if path == self.plugin_root / "SKILL.md":
                raise PermissionError("private permission detail")
            return original_read(path)

        with patch.object(Path, "read_bytes", denied):
            active = self._once(self.registry.snapshot)
            self.assertEqual(active.diagnostics, ({
                "name": "demo", "source": "plugin:example", "reason": "skill_read_failed", "fallback": "last_good"
            },))
            self.assertIn("demo", active.by_name())
            self.provider.side_effect = RuntimeError("provider revoked")
            self.assertEqual(self._once(self.registry.snapshot).diagnostics, (SOURCE_FAILURE,))
            self.provider.side_effect = None
            still_denied = self._once(self.registry.snapshot)
            self.assertEqual(still_denied.diagnostics[0]["fallback"], "ignored")
            self.assertNotIn("demo", still_denied.by_name())
            self.assertEqual(self._once(lambda: self.registry.load("demo")).status, "not_found")
        self.assertEqual(self._once(lambda: self.registry.load("demo")).status, "loaded")

    def test_resource_permission_and_escape_are_still_checked_after_cache_and_recovery(self) -> None:
        self._once(self.registry.snapshot)
        outside = self.root / "private.txt"
        outside.write_text("must not load", encoding="utf-8")
        escaped = self._once(lambda: self.registry.load("demo", resource="../../private.txt"))
        self.assertEqual((escaped.status, escaped.reason), ("error", "skill_resource_path_invalid"))
        self.assertEqual(escaped.content, "")
        original_read = Path.read_bytes

        def denied(path: Path) -> bytes:
            if path == self.plugin_root / "reference.txt":
                raise PermissionError("private resource detail")
            return original_read(path)

        with patch.object(Path, "read_bytes", denied):
            result = self._once(lambda: self.registry.load("demo", resource="reference.txt"))
        self.assertEqual((result.status, result.reason), ("error", "skill_resource_read_failed"))
        self.assertEqual(result.content, "")
        self.assertEqual(self._once(lambda: self.registry.load("demo", resource="reference.txt")).content, "reference body")

    def test_merge_filter_and_known_name_load_do_not_grant_tools(self) -> None:
        _write_skill(self.registry.bundled_root, "bundled-only")
        _write_skill(self.registry.managed_root, "managed-only")
        _write_skill(self.registry.managed_root, "bundled-only")
        snapshot = self._once(self.registry.snapshot)
        self.assertEqual([entry.name for entry in snapshot.entries], ["bundled-only", "demo", "managed-only"])
        self.assertEqual(snapshot.by_name()["bundled-only"].source, "bundled")
        self.assertEqual(snapshot.diagnostics[0]["reason"], "bundled_skill_name_reserved")
        projection = self._once(lambda: self.registry.prompt_catalog_projection(available_tool_names=set()))
        self.assertEqual(projection["entries"], {})
        # Loading a known manual remains allowed; it does not grant its required tools.
        self.assertEqual(self._once(lambda: self.registry.load("demo")).status, "loaded")
        self.provider.side_effect = RuntimeError("source failed")
        failed = self._once(self.registry.snapshot)
        self.assertEqual([entry.name for entry in failed.entries], ["bundled-only", "managed-only"])
        self.assertIn(SOURCE_FAILURE, failed.diagnostics)

    def test_mixed_diagnostics_report_source_failure_separately_from_bad_package(self) -> None:
        managed = _write_skill(self.registry.managed_root, "managed-demo")
        self._once(self.registry.snapshot)
        (managed / "SKILL.md").write_text("invalid update", encoding="utf-8")
        self.provider.side_effect = RuntimeError("private failure")
        projection = self._once(self.registry.prompt_catalog_projection)
        self.assertEqual(set(projection["entries"]), {"managed-demo"})
        self.assertIn("1 项继续使用上一有效版本，0 项无效更新暂未加载", projection["text"])
        self.assertIn("贡献来源暂不可用", projection["text"])
        self.assertNotIn("1 项无效更新", projection["text"])


if __name__ == "__main__":
    unittest.main()
