import unittest
from unittest.mock import Mock

from app.discovery.client import ArmError
from app.discovery.tenants import Tenant, list_tenants


TENANT_ID = "0e4fc522-01e3-48fb-83ef-785404238539"


class TenantTests(unittest.TestCase):
    def test_lists_visible_tenants_with_fallback_name(self):
        client = Mock()
        client.list_items.return_value = iter([{"tenantId": TENANT_ID}])
        self.assertEqual(list_tenants(client), [Tenant(TENANT_ID, TENANT_ID)])
        client.list_items.assert_called_once_with(
            "/tenants", params={"api-version": "2022-12-01"}
        )

    def test_invalid_or_duplicate_tenant_is_rejected(self):
        client = Mock()
        client.list_items.return_value = iter([{"tenantId": "invalid"}])
        with self.assertRaisesRegex(ArmError, "invalid tenant ID"):
            list_tenants(client)
        client.list_items.return_value = iter([
            {"tenantId": TENANT_ID}, {"tenantId": TENANT_ID},
        ])
        with self.assertRaisesRegex(ArmError, "duplicate tenant"):
            list_tenants(client)


if __name__ == "__main__":
    unittest.main()
