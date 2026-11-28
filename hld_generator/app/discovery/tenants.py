"""List tenants accessible to the signed-in user."""

from dataclasses import dataclass
from uuid import UUID

from app.discovery.client import ArmClient, ArmError


@dataclass(frozen=True)
class Tenant:
    id: str
    name: str


def list_tenants(client: ArmClient) -> list[Tenant]:
    tenants = []
    seen = set()
    for item in client.list_items("/tenants", params={"api-version": "2022-12-01"}):
        tenant_id = item.get("tenantId")
        if not isinstance(tenant_id, str):
            raise ArmError("Azure returned an invalid tenant ID")
        try:
            tenant_id = str(UUID(tenant_id))
        except ValueError as error:
            raise ArmError("Azure returned an invalid tenant ID") from error
        if tenant_id in seen:
            raise ArmError("Azure returned a duplicate tenant")
        name = item.get("displayName")
        if name is not None and not isinstance(name, str):
            raise ArmError("Azure returned an invalid tenant name")
        tenants.append(Tenant(tenant_id, name or tenant_id))
        seen.add(tenant_id)
    return tenants
