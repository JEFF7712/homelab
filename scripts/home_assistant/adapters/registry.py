from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..canonical import canonical_hash
from ..client import HomeAssistantClient
from ..models import ActionType, OwnerMode, PlanAction, ResourceDocument
from .base import BaseAdapter

ALLOWLISTED_AREA_FIELDS = ("area_id", "name", "icon", "floor_id", "aliases")
ALLOWLISTED_LABEL_FIELDS = ("label_id", "name", "icon", "color", "description")
ALLOWLISTED_DEVICE_FIELDS = ("id", "name_by_user", "area_id", "disabled_by")
ALLOWLISTED_ENTITY_FIELDS = (
    "entity_id",
    "name",
    "icon",
    "area_id",
    "floor_id",
    "disabled_by",
    "hidden_by",
    "labels",
)


def _filter_dict(data: dict[str, Any], allowlist: tuple[str, ...]) -> dict[str, Any]:
    return {k: data[k] for k in allowlist if k in data and data[k] is not None}


def _writable_update_fields(data: dict[str, Any], id_field: str) -> dict[str, Any]:
    """Drop fields live HA rejects on registry update.

    `disabled_by: integration` is owned by the integration itself; sending it
    back through config/device_registry/update or
    config/entity_registry/update fails with invalid_format. The value stays
    in Git desired state for drift visibility, it is just never written.
    """
    kwargs = {k: v for k, v in data.items() if k != id_field}
    if kwargs.get("disabled_by") == "integration":
        del kwargs["disabled_by"]
    return kwargs


def _upsert_named(
    desired: Any,
    existing: list[dict[str, Any]],
    id_field: str,
    update: Callable[..., Any],
    create: Callable[..., Any],
) -> None:
    """Update the desired entries that exist live by id and create the rest."""
    existing_ids = {item[id_field] for item in existing if id_field in item}
    for item in desired if isinstance(desired, list) else []:
        if not isinstance(item, dict):
            continue
        item_id = item.get(id_field)
        if not item_id:
            continue
        name = item.get("name", item_id.capitalize())
        kwargs = {k: v for k, v in item.items() if k not in (id_field, "name")}
        if item_id in existing_ids:
            update(item_id, name=name, **kwargs)
        else:
            create(name=name, **kwargs)


class _CollectionAdapter(BaseAdapter):
    """A registry exported as one allowlisted, id-sorted collection document."""

    owner_mode = OwnerMode.UI_EDITABLE.value
    allowlist: tuple[str, ...]
    id_field: str

    def canonicalize(self, doc: ResourceDocument) -> ResourceDocument:
        desired = doc.desired if isinstance(doc.desired, list) else []
        clean = [_filter_dict(item, self.allowlist) for item in desired]
        clean.sort(key=lambda x: str(x.get(self.id_field, "")))
        return ResourceDocument(
            schema_version=doc.schema_version,
            kind=self.kind,
            key=doc.key,
            owner_mode=self.owner_mode,
            desired=clean,
        )

    def verify(self, client: HomeAssistantClient, doc: ResourceDocument) -> bool:
        live = self.export_from_live(client)
        if not live:
            return False
        return canonical_hash(live[0].desired) == canonical_hash(
            self.canonicalize(doc).desired
        )


class AreaRegistryAdapter(_CollectionAdapter):
    kind = "area"
    allowlist = ALLOWLISTED_AREA_FIELDS
    id_field = "area_id"

    def export_from_live(self, client: HomeAssistantClient) -> list[ResourceDocument]:
        areas = client.list_areas()
        clean_areas = [
            _filter_dict(a, ALLOWLISTED_AREA_FIELDS)
            for a in sorted(areas, key=lambda x: str(x.get("area_id", "")))
        ]
        return [
            ResourceDocument(
                kind=self.kind,
                key="collection",
                owner_mode=self.owner_mode,
                desired=clean_areas,
            )
        ]

    def validate(self, doc: ResourceDocument) -> list[str]:
        errors: list[str] = []
        if not isinstance(doc.desired, list):
            return ["Area collection must be a list of area objects"]
        seen_ids: set[str] = set()
        for idx, area in enumerate(doc.desired):
            if not isinstance(area, dict):
                errors.append(f"Area at index {idx} must be a mapping")
                continue
            aid = area.get("area_id")
            if not aid:
                errors.append(f"Area at index {idx} missing required 'area_id'")
            elif aid in seen_ids:
                errors.append(f"Duplicate area_id '{aid}' at index {idx}")
            else:
                seen_ids.add(aid)
        return errors

    def apply(self, client: HomeAssistantClient, action: PlanAction) -> None:
        if action.action in (ActionType.CREATE, ActionType.UPDATE):
            _upsert_named(
                action.after,
                client.list_areas(),
                "area_id",
                client.update_area,
                client.create_area,
            )

    def delete(self, client: HomeAssistantClient, key: str) -> None:
        pass


class LabelRegistryAdapter(_CollectionAdapter):
    kind = "label"
    allowlist = ALLOWLISTED_LABEL_FIELDS
    id_field = "label_id"

    def export_from_live(self, client: HomeAssistantClient) -> list[ResourceDocument]:
        labels = client.list_labels()
        clean_labels = [
            _filter_dict(lbl, ALLOWLISTED_LABEL_FIELDS)
            for lbl in sorted(labels, key=lambda x: str(x.get("label_id", "")))
        ]
        return [
            ResourceDocument(
                kind=self.kind,
                key="collection",
                owner_mode=self.owner_mode,
                desired=clean_labels,
            )
        ]

    def validate(self, doc: ResourceDocument) -> list[str]:
        errors: list[str] = []
        if not isinstance(doc.desired, list):
            return ["Label collection must be a list of label objects"]
        seen_ids: set[str] = set()
        for idx, label in enumerate(doc.desired):
            if not isinstance(label, dict):
                errors.append(f"Label at index {idx} must be a mapping")
                continue
            lid = label.get("label_id")
            if not lid:
                errors.append(f"Label at index {idx} missing required 'label_id'")
            elif lid in seen_ids:
                errors.append(f"Duplicate label_id '{lid}' at index {idx}")
            else:
                seen_ids.add(lid)
        return errors

    def apply(self, client: HomeAssistantClient, action: PlanAction) -> None:
        if action.action in (ActionType.CREATE, ActionType.UPDATE):
            _upsert_named(
                action.after,
                client.list_labels(),
                "label_id",
                client.update_label,
                client.create_label,
            )

    def delete(self, client: HomeAssistantClient, key: str) -> None:
        pass


class DeviceRegistryAdapter(_CollectionAdapter):
    kind = "device"
    allowlist = ALLOWLISTED_DEVICE_FIELDS
    id_field = "id"

    def export_from_live(self, client: HomeAssistantClient) -> list[ResourceDocument]:
        devices = client.list_devices()
        # Only export devices with user customizations (e.g. name_by_user, area_id)
        customized: list[dict[str, Any]] = []
        for d in devices:
            if d.get("name_by_user") or d.get("area_id") or d.get("disabled_by"):
                customized.append(_filter_dict(d, ALLOWLISTED_DEVICE_FIELDS))
        customized.sort(key=lambda x: str(x.get("id", "")))
        return [
            ResourceDocument(
                kind=self.kind,
                key="collection",
                owner_mode=self.owner_mode,
                desired=customized,
            )
        ]

    def validate(self, doc: ResourceDocument) -> list[str]:
        if not isinstance(doc.desired, list):
            return ["Device collection must be a list"]
        return []

    def apply(self, client: HomeAssistantClient, action: PlanAction) -> None:
        if action.action in (ActionType.CREATE, ActionType.UPDATE):
            desired_devices = action.after if isinstance(action.after, list) else []
            for dev in desired_devices:
                if isinstance(dev, dict) and "id" in dev:
                    client.update_device(
                        dev["id"], **_writable_update_fields(dev, "id")
                    )

    def delete(self, client: HomeAssistantClient, key: str) -> None:
        pass


class EntityRegistryAdapter(_CollectionAdapter):
    kind = "entity"
    allowlist = ALLOWLISTED_ENTITY_FIELDS
    id_field = "entity_id"

    def export_from_live(self, client: HomeAssistantClient) -> list[ResourceDocument]:
        entities = client.list_entities()
        # Export entities with user customizations (name, icon, area_id, labels, etc.)
        customized: list[dict[str, Any]] = []
        for e in entities:
            if (
                e.get("name")
                or e.get("icon")
                or e.get("area_id")
                or e.get("disabled_by")
                or e.get("hidden_by")
                or e.get("labels")
            ):
                customized.append(_filter_dict(e, ALLOWLISTED_ENTITY_FIELDS))
        customized.sort(key=lambda x: str(x.get("entity_id", "")))
        return [
            ResourceDocument(
                kind=self.kind,
                key="collection",
                owner_mode=self.owner_mode,
                desired=customized,
            )
        ]

    def validate(self, doc: ResourceDocument) -> list[str]:
        if not isinstance(doc.desired, list):
            return ["Entity collection must be a list"]
        return []

    def apply(self, client: HomeAssistantClient, action: PlanAction) -> None:
        if action.action in (ActionType.CREATE, ActionType.UPDATE):
            desired_entities = action.after if isinstance(action.after, list) else []
            for ent in desired_entities:
                if isinstance(ent, dict) and "entity_id" in ent:
                    client.update_entity(
                        ent["entity_id"],
                        **_writable_update_fields(ent, "entity_id"),
                    )

    def delete(self, client: HomeAssistantClient, key: str) -> None:
        pass
