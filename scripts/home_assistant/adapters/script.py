from __future__ import annotations

from ..canonical import canonical_hash
from ..client import HomeAssistantClient, HomeAssistantNotFoundError
from ..models import ActionType, OwnerMode, PlanAction, ResourceDocument
from .base import BaseAdapter, export_entity_configs


class ScriptAdapter(BaseAdapter):
    kind = "script"
    owner_mode = OwnerMode.UI_EDITABLE.value

    def export_from_live(self, client: HomeAssistantClient) -> list[ResourceDocument]:
        return export_entity_configs(self, client, "script.", client.get_script)

    def validate(self, doc: ResourceDocument) -> list[str]:
        errors: list[str] = []
        if not isinstance(doc.desired, dict):
            return ["Script configuration must be a mapping"]
        has_sequence = (
            "sequence" in doc.desired
            or "action" in doc.desired
            or "actions" in doc.desired
        )
        if not has_sequence:
            errors.append("Script missing required 'sequence' or 'actions' field")
        return errors

    def apply(self, client: HomeAssistantClient, action: PlanAction) -> None:
        if action.action in (ActionType.CREATE, ActionType.UPDATE):
            if not isinstance(action.after, dict):
                raise ValueError(
                    f"Cannot apply script {action.key}: payload must be a dict"
                )
            client.save_script(action.key, action.after)
        elif action.action == ActionType.DELETE:
            client.delete_script(action.key)

    def verify(self, client: HomeAssistantClient, doc: ResourceDocument) -> bool:
        try:
            live = client.get_script(doc.key)
            return canonical_hash(live) == canonical_hash(doc.desired)
        except HomeAssistantNotFoundError:
            return False

    def delete(self, client: HomeAssistantClient, key: str) -> None:
        client.delete_script(key)
