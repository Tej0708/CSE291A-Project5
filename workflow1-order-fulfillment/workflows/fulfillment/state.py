from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from .dataset import FulfillmentDataset


@dataclass
class FulfillmentState:
    """Mutable state for one isolated fulfillment run."""

    order_id: str
    inventory: dict[str, dict[str, Any]]
    order_status: str
    reservations: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    shipments: dict[str, dict[str, Any]] = field(default_factory=dict)
    idempotency_keys: set[str] = field(default_factory=set)

    @classmethod
    def from_dataset(
        cls,
        dataset: FulfillmentDataset,
        order_id: str,
    ) -> "FulfillmentState":
        order = dataset.get_order(order_id)

        inventory = {
            product_id: record.model_dump(mode="json")
            for product_id, record in dataset.inventory.items()
        }

        return cls(
            order_id=order_id,
            inventory=deepcopy(inventory),
            order_status=order.order_status,
        )

    def snapshot(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "order_status": self.order_status,
            "inventory": deepcopy(self.inventory),
            "reservations": deepcopy(self.reservations),
            "shipments": deepcopy(self.shipments),
            "idempotency_keys": sorted(self.idempotency_keys),
        }

    def restore(self, snapshot: dict[str, Any]) -> None:
        """Restore an isolated simulated checkpoint in place, without aliasing it.

        Validate the representation before assigning anything. This is not a
        business-rule verifier; recovery selects checkpoints using provenance.
        """
        required = {'order_id', 'order_status', 'inventory', 'reservations',
                    'shipments', 'idempotency_keys'}
        if not isinstance(snapshot, dict) or snapshot.keys() != required:
            raise ValueError('Invalid fulfillment checkpoint fields')
        if snapshot['order_id'] != self.order_id:
            raise ValueError('Checkpoint belongs to a different order')
        restored = deepcopy(snapshot)
        if (not isinstance(restored['order_status'], str)
                or any(not isinstance(restored[key], dict)
                       for key in ('inventory', 'reservations', 'shipments'))
                or not isinstance(restored['idempotency_keys'], list)
                or any(not isinstance(key, str) for key in restored['idempotency_keys'])):
            raise ValueError('Invalid fulfillment checkpoint types')
        keys = set(restored['idempotency_keys'])
        if len(keys) != len(restored['idempotency_keys']):
            raise ValueError('Duplicate checkpoint idempotency keys')
        if (any(not isinstance(row, dict) for row in restored['inventory'].values())
                or any(not isinstance(row, dict) for row in restored['shipments'].values())
                or any(not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows)
                       for rows in restored['reservations'].values())):
            raise ValueError('Invalid fulfillment checkpoint records')
        self.inventory = restored['inventory']
        self.order_status = restored['order_status']
        self.reservations = restored['reservations']
        self.shipments = restored['shipments']
        self.idempotency_keys = keys
