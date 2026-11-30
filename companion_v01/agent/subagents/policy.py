"""Real actor authority shared by Agent session controls."""

def is_subagent_operator(engine, *, channel: str, actor_id: str) -> bool:
    from companion_v01.channels.qq.identity import resolve_qq_actor_relation
    policy = getattr(engine, "owner_private_policy", None)
    return resolve_qq_actor_relation(client_mode=channel, actor_stable_id=actor_id,
        master_qq=getattr(policy, "master_qq", "")) == "owner"
