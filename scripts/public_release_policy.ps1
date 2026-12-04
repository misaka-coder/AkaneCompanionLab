# The exporter and the auditor use the same admission policy. Unknown top-level
# files, character-pack members, media types and operational directories stay local.
function Test-PublicRealArt {
    param([string]$Path)
    return $Path -match '^desktop_pet_creator_kit/characters/akane_v1/assets/characters/default/(angry|bored|coding|cry|dizzy|drink|eat|listen|no|normal|pat_head|poke|read|shock|shy|sing|sleep|smug|watch)\.png$' -or $Path -in @(
        "web/assets/scenes/家/白天客厅.png", "web/assets/scenes/家/夜晚客厅.png"
    )
}

function Test-PublicPlaceholder {
    param([string]$Path)
    return $Path -match '^(web/assets|desktop_pet_next/src/assets)/characters/猫娘/(侧耳听|偷吃被抓|卖萌|听歌中|困困|困惑|开心|得意|思考中|打哈欠|无语|正常|气鼓鼓|求摸摸|病娇|脸红|被摸头)\.png$' -or
        $Path -match '^web/assets/backgrounds/default/(morning|afternoon|evening|night)\.png$' -or
        $Path -match '^desktop_pet_next/src/workbench/assets/bg_(day|night)(_neutral)?\.png$' -or
        $Path -match '^web/assets/shop/(meal|drink|dessert|gift)\.png$' -or
        $Path -eq 'desktop_pet_next/src-tauri/icons/icon.ico'
}

function Test-PublicFileExcluded {
    param([Parameter(Mandatory = $true)][string]$RelativePath)
    $p = $RelativePath.Replace('\', '/').ToLowerInvariant()
    if ($p -match '(^|/)(\.git|\.venv|\.claude|\.codex|\.pytest_cache|\.ruff_cache|__pycache__|_local|node_modules|target|dist|artifacts|local_research|runtime_logs|users_data|live2d)(/|$)') { return $true }
    if ($p -notmatch '/') {
        return $p -notmatch '^((\.env(\.backend)?\.example|\.gitignore|\.gitattributes|license|notice|manifest\.in|pyproject\.toml)|(assets_license|changelog|code_of_conduct|contributing|public_release|readme(_en)?|security|third_party_notices)\.md|(akane_paths|config|launch_akane_memory_v01)\.py|requirements(-(backend(-runtime)?|dev|ml|packages|runtime))?\.txt|run_(qq_workshop_self_check|quick_regression)\.ps1|start_akane(\.bat|_(local_capabilities|next|petdesk(_release)?|scene)\.(bat|ps1))|(启动_akane(桌宠)?|启动_片刻小屋|打开_akane工作台)\.bat)$'
    }
    if (Test-PublicRealArt $p) { return $false }
    # A shipped runtime prompt referenced by preset.toml, not workspace guidance.
    if ($RelativePath.Replace('\', '/') -ceq 'companion_v01/prompts/harness/agents.md') { return $false }
    if ($p -match '^desktop_pet_creator_kit/characters/') {
        return $p -notmatch '^desktop_pet_creator_kit/characters/akane_v1/(character\.(toml|json)|persona\.md|stories/(midnight_omelette|twilight_tea_party)\.md)$'
    }
    if ($p -match '^web/assets/') { return $p -notmatch '^web/assets/shop/(meal|drink|dessert|gift)\.svg$' }
    if ($p -match '^deploy/') {
        return $p -notin @('deploy/public-package-supply.json','deploy/capability_requirements.json','deploy/bots.example.toml','deploy/qq_profiles.example.toml','deploy/env/.env.vps.example','deploy/nginx/akane.nginx.conf.example','deploy/systemd/akane@.service.example')
    }
    if ($p -notmatch '^(\.github|akane_plugin|companion_v01|desktop_pet_creator_kit|desktop_pet_next|docs|examples|plugins|scripts|services|skills|tests|web)/') { return $true }
    if ($p -match '^docs/(archive|evidence|evals|fixtures|plans|research_learning_agent_prompts|magnetic_chaos_pendulum_video|video_01_assets)/' -or
        $p -match '^docs/(cloud_|vps_|akane_multi_bot_host_recovery|mechanical_section_view|reference/bilibili_coin_validation|workspace_hygiene|productization_work_session_|video_01_|qq_finance_assistant_emquant|finance_push_|akane_pure_local_test|our_story|memory_precision_retrieval)' -or
        ($p -match '^docs/' -and $p -match '(ticket\.md$|handoff|_backlog\.md$|recon_brief|agent_prompt|_notes\.md$|collaboration_protocol|multi_agent|research|_findings|_comparison|_refinement|_visual_batches|cliproxyapi|_diagnostics|_202[0-9]{5})')) { return $true }
    if ($p -match '^examples/' -and $p -notmatch '^examples/(desktop_features/|plugins/|three_core_minimal_host\.py$)') { return $true }
    if ($p -match '^(companion_v01/assets/qq_help/|desktop_pet_next/(src/(assets|mesh-trial)/|scripts/(import-mesh-trial|mesh-trial-|cecilia-portraits)|mesh-trial\.html$)|web/vendor/live2d/|scripts/cecilia_irodori_bundle/|tests/test_cecilia_irodori_bundle)' -or
        $p -match '^scripts/(mobile_relogin_cloud_bot|relogin_cloud_bot|restart_local_qq_test|start_akane_local_media)\.' -or
        $p -match '(^|/)(\.env[^/]*|agents\.md|claude\.md)$') { return $true }
    if ($p.EndsWith('.svg')) { return $p -ne 'desktop_pet_next/src/workbench/resources/spring-preview.svg' }
    if ($p.EndsWith('/.gitignore') -or $p.EndsWith('/py.typed')) { return $false }
    return [IO.Path]::GetExtension($p) -notin @('.py','.rs','.vue','.js','.mjs','.cjs','.ts','.css','.html','.toml','.lock','.json','.md','.txt','.yml','.yaml','.ps1','.sh','.bat','.cmd')
}
