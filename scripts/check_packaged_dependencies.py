from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import json
import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from companion_v01.distribution_artifacts import audit_distribution_artifact
from scripts.package_release_versions import expected_package_version


@dataclass(frozen=True)
class PackageSpec:
    distribution: str
    import_name: str
    required_attributes: tuple[str, ...] = ()


PACKAGES: tuple[PackageSpec, ...] = (
    PackageSpec("capcore", "capcore", ("CapabilityToolSpec", "CapabilityResult", "InvocationContext")),
    PackageSpec("capcore-adapter-mcp", "capcore_adapter_mcp", ("McpStdioCapabilityAdapter",)),
    PackageSpec(
        "capcore-adapter-python",
        "capcore_adapter_python",
        ("PythonCapabilityAdapter", "PythonCapabilitySpec"),
    ),
    PackageSpec(
        "capcore-adapter-speech",
        "capcore_adapter_speech",
        ("EdgeTTSClient", "OpenAICompatASRAdapter", "SynthesizedAudio"),
    ),
    PackageSpec("capcore-adapter-comfyui", "capcore_adapter_comfyui", ("ComfyUiCapabilityAdapter",)),
    PackageSpec("charpack-core", "charpack_core"),
    PackageSpec(
        "channelcore-onebot",
        "channelcore_onebot",
        ("normalize_action_response", "validate_onebot_identity", "MessageChain.render_text_with_mentions",
         "QuotedMessage.chain", "ForwardNode.chain"),
    ),
    PackageSpec("promptpack-core", "promptpack_core", ("PromptBlock", "PromptBlockRegistry")),
    PackageSpec(
        "capcore-provider-native-tools",
        "capcore_provider_native_tools",
        ("run_native_tool_invocation",),
    ),
    PackageSpec("capcore-provider-openai", "capcore_provider_openai", ("build_openai_chat_tool_set",)),
    PackageSpec(
        "capcore-provider-anthropic",
        "capcore_provider_anthropic",
        ("build_anthropic_messages_tool_set",),
    ),
    PackageSpec(
        "memcore-kernel",
        "memcore",
        (
            "build_native_memory_tool_specs",
            "coerce_memory_metadata",
            "memory_metadata_has_signal",
            "CONTEXT_SURFACE_VERSION",
            "CONTEXT_SURFACE_MESSAGE_METADATA_VERSION",
            "MemorySystem.build_context_surface",
            "MemorySystem.import_completed_turn",
            "MemorySystem.get_turn",
            "MemorySystem.get_turn_entries",
            "MemorySystem.resolve_human_input",
            "MemorySystem.fork_before_input",
        ),
    ),
    PackageSpec(
        "voicecore",
        "voicecore",
        ("VoiceEvent", "reduce_event", "voice_event_to_dict"),
    ),
)


def audit_installed_packages() -> tuple[list[dict[str, str]], list[str]]:
    installed: list[dict[str, str]] = []
    errors: list[str] = []

    for spec in PACKAGES:
        try:
            dist = importlib.metadata.distribution(spec.distribution)
        except importlib.metadata.PackageNotFoundError:
            errors.append(f"{spec.distribution}:not_installed")
            continue

        artifact = audit_distribution_artifact(dist)
        version = artifact.version
        if version != expected_package_version(spec.distribution):
            errors.append(f"{spec.distribution}:version_mismatch:{version}")
        if not artifact.ok:
            errors.append(f"{spec.distribution}:{artifact.reason}")

        try:
            module = importlib.import_module(spec.import_name)
        except Exception as exc:  # pragma: no cover - exercised by bootstrap failures
            errors.append(f"{spec.distribution}:import_failed:{exc.__class__.__name__}")
            continue
        missing_attributes: list[str] = []
        for attribute_path in spec.required_attributes:
            target = module
            for segment in attribute_path.split("."):
                if not hasattr(target, segment):
                    missing_attributes.append(attribute_path)
                    break
                target = getattr(target, segment)
        if missing_attributes:
            errors.append(f"{spec.distribution}:runtime_contract_missing:{','.join(missing_attributes)}")
        if spec.distribution == "capcore-adapter-speech":
            normalized_session = getattr(module, "NormalizedASRSession", None)
            missing_session_methods = tuple(
                attribute
                for attribute in ("supports_turn_commit", "commit_turn", "finish_call")
                if not hasattr(normalized_session, attribute)
            )
            if missing_session_methods:
                errors.append(
                    "capcore-adapter-speech:runtime_contract_missing:"
                    "NormalizedASRSession."
                    + ",NormalizedASRSession.".join(missing_session_methods)
                )

        installed.append(
            {
                "distribution": spec.distribution,
                "version": version,
                "module": spec.import_name,
            }
        )

    return installed, errors


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Reject missing, wrong-version, editable, or source-directory Akane package installs.",
    )
    parser.add_argument("--json", action="store_true", help="Emit one JSON result instead of human-readable lines.")
    args = parser.parse_args()

    installed, errors = audit_installed_packages()
    payload = {
        "ok": not errors,
        "expected_versions": {spec.distribution: expected_package_version(spec.distribution) for spec in PACKAGES},
        "package_count": len(PACKAGES),
        "installed": installed,
        "errors": errors,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    elif errors:
        print("AKANE_PACKAGED_DEPENDENCIES_FAILED")
        for error in errors:
            print(f"- {error}")
    else:
        print("AKANE_PACKAGED_DEPENDENCIES_OK")
        print(f"packages: {len(installed)}")
        print("versions: exact requirements-packages.txt pins")
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
