from fastapi.testclient import TestClient


def test_list_vendors_returns_only_active(client: TestClient) -> None:
    response = client.get("/vendors")

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2
    names = {vendor["name"] for vendor in data}
    assert names == {"ACME Corp", "BuildRight Inc"}
    assert all(vendor["is_active"] is True for vendor in data)


def test_get_vendor_by_id_returns_vendor_details(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["ACME Corp"]
    response = client.get(f"/vendors/{vendor_id}")

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == vendor_id
    assert data["name"] == "ACME Corp"
    assert data["payment_terms"] == "NET30"
    assert data["category"] == "materials"


def test_get_vendor_by_id_returns_404_for_unknown_vendor(client: TestClient) -> None:
    response = client.get("/vendors/not-a-real-id")

    assert response.status_code == 404
    assert response.json() == {"detail": "Vendor not found"}
