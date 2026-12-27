from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

from ..canonical import strip_volatile
from ..client import HomeAssistantClient, HomeAssistantNotFoundError
from ..models import OwnerMode, PlanAction, ResourceDocument


class BaseAdapter(ABC):
    """Abstract base class for all Home Assistant resource adapters."""

    kind: str
    owner_mode: str = OwnerMode.UI_EDITABLE.value
    supports_mutation: bool = True

    @abstractmethod
    def export_from_live(self, client: HomeAssistantClient) -> list[ResourceDocument]:
        """Query Home Assistant and return live configuration documents for this kind."""
        raise NotImplementedError

    def canonicalize(self, doc: ResourceDocument) -> ResourceDocument:
        """Strip volatile fields and format resource into canonical representation."""
        return ResourceDocument(
            schema_version=doc.schema_version,
            kind=self.kind,
            key=doc.key,
            owner_mode=self.owner_mode,
            desired=strip_volatile(doc.desired),
            metadata=dict(doc.metadata),
        )

    @abstractmethod
    def validate(self, doc: ResourceDocument) -> list[str]:
        """Validate resource against schema and internal reference integrity. Return error messages."""
        raise NotImplementedError

    @abstractmethod
    def apply(self, client: HomeAssistantClient, action: PlanAction) -> None:
        """Mutate Home Assistant to realize the desired state in action."""
        raise NotImplementedError

    @abstractmethod
    def verify(self, client: HomeAssistantClient, doc: ResourceDocument) -> bool:
        """Read back from Home Assistant and verify semantic equality with desired state."""
        raise NotImplementedError

    @abstractmethod
    def delete(self, client: HomeAssistantClient, key: str) -> None:
        """Remove resource from Home Assistant."""
        raise NotImplementedError


def export_entity_configs(
    adapter: BaseAdapter,
    client: HomeAssistantClient,
    prefix: str,
    get_config: Callable[[str], Any],
) -> list[ResourceDocument]:
    """One document per <prefix>* entity, keyed by unique_id or the bare id."""
    docs: list[ResourceDocument] = []
    for ent in client.list_entities():
        entity_id = ent.get("entity_id", "")
        if entity_id.startswith(prefix):
            key = ent.get("unique_id") or entity_id.removeprefix(prefix)
            try:
                config = get_config(key)
            except HomeAssistantNotFoundError:
                continue
            docs.append(
                ResourceDocument(
                    kind=adapter.kind,
                    key=key,
                    owner_mode=adapter.owner_mode,
                    desired=config,
                    metadata={"entity_id": entity_id},
                )
            )
    return docs
