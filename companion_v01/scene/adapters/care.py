from companion_v01.care.config import normalize_desktop_care_config
from companion_v01.care.shop_settings import upsert_scene_shop_item
from companion_v01.characters.pack_config import load_character_care_config
from ..contracts import CareState, Identity, ShopItem


class CarePort:
    def __init__(self, module, resources):
        self.module = module
        self.resources = resources

    def config(self, identity: Identity) -> dict:
        return normalize_desktop_care_config(load_character_care_config(self.resources, identity.character_pack_id))

    def snapshot(self, identity: Identity) -> CareState:
        config = self.config(identity)
        if not self.module.enabled or not config["enabled"]:
            return CareState(enabled=False, reason="care_disabled")
        result = self.module.runtime.snapshot_for_desktop(
            profile_user_id=identity.profile_user_id, character_pack_id=identity.character_pack_id,
            care_config=config,
        )
        state = result["snapshot"]
        return CareState(enabled=True, **{key: state[key] for key in
            ("coins", "hunger", "energy", "affection", "inventory")})

    def shop(self, identity: Identity) -> list[ShopItem]:
        return [ShopItem(**{k: item[k] for k in ("id", "name", "price", "effects")},
                         description=item.get("description", "")) for item in self.config(identity)["shop_items"]]

    def add_shop_item(self, identity: Identity, *, name: str, price: int, description: str, effects: dict[str, int], icon: str = "cookie", item_id: str = "") -> dict:
        result = upsert_scene_shop_item(
            self.resources, identity.character_pack_id, name=name, price=price,
            description=description, effects=effects, icon=icon, item_id=item_id,
        )
        return result["item"] if result["ok"] else result

    def action(self, identity: Identity, *, kind: str, target: str, count: int = 1, request_id: str = "") -> dict:
        config = self.config(identity)
        if not self.module.enabled or not config["enabled"]:
            return {"ok": False, "reason": "care_disabled"}
        return self.module.runtime.perform_desktop_action(
            profile_user_id=identity.profile_user_id, character_pack_id=identity.character_pack_id,
            care_config=config, action=kind, item_id=target, count=count, request_id=request_id,
        )
