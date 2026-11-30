# Client Mode Architecture

The current per-file map is [channels/README.md](../companion_v01/channels/README.md). Client declarations, prompt selection, tool availability, reply projection and actual delivery have separate owners. The retired Web client is not a dependency of the active [scene API](../companion_v01/scene/README.md).

## Current modes and declarations

| ClientMode wire value | Current resolution | Minimum presentation capabilities |
| --- | --- | --- |
| `scene_static` | Implemented; default mode | speech_segments, background, static_sprite |
| `scene_live2d` | Declared, not implemented; falls back to scene_static | speech_segments, background, live2d |
| `desktop_pet` | Implemented | speech_segments |
| `qq_text` | Implemented | speech_segments |

[channels/protocol.py](../companion_v01/channels/protocol.py) owns ClientMode, ClientCapability, the four default capability tuples, normalization and ClientProtocolContext. Unknown mode values and the historical gal alias retain the scene_static fallback. Empty/invalid capability input retains the original per-mode defaults; valid declarations are filtered and deduplicated.

[channels/modes.py](../companion_v01/channels/modes.py) owns ModeProfile and ModeProfileRegistry. It preserves requested_mode separately from effective_mode and returns the original degraded_from/degrade_reason when a mode is unimplemented or required presentation capabilities are missing. It does not select tools or authorize execution.

## From a request to delivery

```text
QQ / desktop / scene / HTTP request
  → prompts/context/environment → ModeProfileRegistry
  → ClientProtocolContext
  ├─ PromptProfileRegistry: prompt blocks and context modules
  ├─ CapabilityRegistry / exposure: tool descriptions and current availability
  └─ Agent generation → replies/normalization
       → OutputAdapterRegistry → output state
       → channel delivery / desktop events / scene Presentation and receipts
```

The original engine holds the mode and output registries. Protocol classes contain request data; they do not hold conversation queues, playback state, room state or delivery acknowledgements. Source selection and trusted actor identity remain the responsibility of the existing entry and conversation paths.

## Prompt profiles

[prompts/profiles.py](../companion_v01/prompts/profiles.py) owns PromptProfileRegistry. The current system-block sets are SCENE_STATIC_SYSTEM_BLOCKS, DESKTOP_PET_SYSTEM_BLOCKS and QQ_TEXT_SYSTEM_BLOCKS in [prompts/blocks.py](../companion_v01/prompts/blocks.py). The actual stable role and dynamic context are assembled by the [prompt pipeline](../companion_v01/prompts/README.md).

QQ conversation rules are selected from the trusted group/private and owner relation. Speech-language policy uses the original voice service. Clients declaring scene_presentation_v1 select the existing [scene/presentation/model_contract.py](../companion_v01/scene/presentation/model_contract.py) adapter with its beats contract; that contract is not the generic QQ/desktop reply schema.

[prompts/domains.py](../companion_v01/prompts/domains.py) retains the historical domain payload compatibility. Every requested domain resolves to default; it currently contributes no prompt text and no tool restriction. It must not be interpreted as an authorization boundary or reintroduced as a second client registry.

## Tools and execution

[tools/exposure/registry.py](../companion_v01/tools/exposure/registry.py) owns CapabilityRegistry. The existing modules, current material/offer readiness, discovery and policy determine what is exposed; execution still checks its original trusted source, permissions and real implementation. A client capability declaration is not proof of permission or availability.

Current module layer labels include qq_delivery for QQ file/sticker/OneBot/audio adapters and desktop_workspace for desktop workspace/file adapters. web_scene is a historical layer label, not a current NPC, gift or artifact tool surface. The [tool map](../companion_v01/tools/README.md) describes current implementations; the [retirement record](archive/tool_protocol_presentation/retired_host_tool_surfaces_v1.md) preserves the earlier removal reasons and names, not a current capability inventory.

Shared memory, materials, care, jobs, voice and execution retain their existing service instances. Creating an image or choosing a resource is separate from sending it. QQ-specific cards use shared rendering primitives and hand the resulting path to QQ delivery.

## Output projection and scene state

[replies/client_projection.py](../companion_v01/replies/client_projection.py) owns OutputAdapterRegistry and its SceneStaticOutputAdapter, QQTextOutputAdapter and DesktopPetOutputAdapter. QQ strips scene/character/Live2D/pet renderer fields; the desktop adapter keeps the existing outfit/activity projection and removes legacy scene renderer fields. The output registry uses effective_mode.

[replies/state.py](../companion_v01/replies/state.py) owns SceneState, CharacterState, Live2DState, PetState and RuntimeState. Their defaults and public serialization remain unchanged. These are reply data schemas, not the authoritative scene-room or frontend state store.

The [scene map](../companion_v01/scene/README.md) explains room actions, resources, story runs and per-beat delivery receipts. The [rendering map](../companion_v01/rendering/README.md) explains image creation/cache; the [character map](../companion_v01/characters/README.md) explains resource declarations and the original sticker manifest.

## Directed dialogue

[QQ commands/directed.py](../companion_v01/channels/qq/commands/directed.py) parses single-turn character/service entries and builds their help entries. It yields to built-in and plugin commands. [conversation/targets.py](../companion_v01/conversation/targets.py) validates host-owned targets, service personas and memory domains and restores trusted selections; it does not import QQ or start another agent loop.

The unreachable GenericNPCRuntime was removed. Its old on-disk data and instance-migration support are preserved. Current service-persona dialogue uses the ordinary Agent turn with its validated target.

## Extending a client

1. Declare the real wire mode/capabilities in channels/protocol.py and its resolution in channels/modes.py. Keep unimplemented modes explicit.
2. Select the required prompt blocks/modules in prompts/profiles.py. Keep identity and business evidence in their existing owners.
3. Add actual capability adapters and exposure to tools where needed; preserve independent execution authorization and truthful unavailable states.
4. Add an output adapter in replies/client_projection.py and only the required output schema in replies/state.py.
5. Wire the entry, queue/turn invocation and actual delivery in the client channel. Reuse the existing conversation, memory and service instances.
6. Update the local development maps and run the relevant mode, prompt, tool, output and real channel behavior checks.

Tests include test_client_protocol, test_client_mode_architecture_docs, test_prompt_builder, test_response_context, test_tool_exposure_wire, test_final_response_contract and the channel/scene suites listed in their maps. Native UI, device audio and production providers require their own environment checks; isolated tests do not claim those have passed.
