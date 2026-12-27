from __future__ import annotations

from ..canonical import canonical_hash
from ..client import HomeAssistantClient, HomeAssistantNotFoundError
from ..models import ActionType, OwnerMode, PlanAction, ResourceDocument
from .base import BaseAdapter, export_entity_configs


class SceneAdapter(BaseAdapter):
    kind = "scene"
    owner_mode = OwnerMode.UI_EDITABLE.value

    def export_from_live(self, client: HomeAssistantClient) -> list[ResourceDocument]:
        return export_entity_configs(self, client, "scene.", client.get_scene)

    def validate(self, doc: ResourceDocument) -> list[str]:
        errors: list[str] = []
        if not isinstance(doc.desired, dict):
            return ["Scene configuration must be a mapping"]
        if not doc.desired.get("name"):
            errors.append("Scene missing required 'name' field")
        if "entities" not in doc.desired:
            errors.append("Scene missing required 'entities' field")
        return errors

    def apply(self, client: HomeAssistantClient, action: PlanAction) -> None:
        if action.action in (ActionType.CREATE, ActionType.UPDATE):
            if not isinstance(action.after, dict):
                raise ValueError(
                    f"Cannot apply scene {action.key}: payload must be a dict"
                )
            client.save_scene(action.key, action.after)
        elif action.action == ActionType.DELETE:
            client.delete_scene(action.key)

    def verify(self, client: HomeAssistantClient, doc: ResourceDocument) -> bool:
        try:
            live = client.get_scene(doc.key)
            return canonical_hash(live) == canonical_hash(doc.desired)
        except HomeAssistantNotFoundError:
            return False

    def delete(self, client: HomeAssistantClient, key: str) -> None:
        client.delete_scene(key)
