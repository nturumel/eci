from fastapi.testclient import TestClient


def _po_payload(vendor_id: str) -> dict:
    return {
        "vendor_id": vendor_id,
        "line_items": [
            {
                "sku": "SKU-1001",
                "description": "Lumber 2x4",
                "qty_ordered": 10,
                "unit_cost": 5.25,
            },
            {
                "sku": "SKU-1002",
                "description": "Drywall Sheet",
                "qty_ordered": 4,
                "unit_cost": 11.0,
            },
        ],
    }


def _receive_payload(line_item_id: str, qty: int = 10) -> dict:
    return {
        "received_by": "warehouse.user",
        "line_items": [{"line_item_id": line_item_id, "qty_received": qty}],
    }


# --- Create PO ---


def test_create_purchase_order_persists_line_items(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    response = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["ACME Corp"]))

    assert response.status_code == 200
    data = response.json()
    assert data["vendor_id"] == seeded_vendor_ids["ACME Corp"]
    assert data["status"] == "DRAFT"
    assert len(data["line_items"]) == 2
    assert data["line_items"][0]["qty_received"] == 0


def test_create_po_with_nonexistent_vendor_returns_404(client: TestClient) -> None:
    payload = {**_po_payload("nonexistent-vendor-id")}
    response = client.post("/purchase-orders", json=payload)

    assert response.status_code == 404
    assert response.json() == {"detail": "Vendor not found"}


def test_create_po_with_inactive_vendor_returns_422(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    response = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["OldSupplier"]))

    assert response.status_code == 422
    assert "inactive" in response.json()["detail"]


def test_create_po_with_no_line_items_returns_422(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    payload = {"vendor_id": seeded_vendor_ids["ACME Corp"], "line_items": []}
    response = client.post("/purchase-orders", json=payload)

    assert response.status_code == 422
    assert "at least one line item" in response.json()["detail"]


# --- Get PO ---


def test_get_purchase_order_by_id_returns_full_detail(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    created = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["ACME Corp"]))
    po_id = created.json()["id"]

    response = client.get(f"/purchase-orders/{po_id}")

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == po_id
    assert len(data["line_items"]) == 2


def test_get_purchase_order_returns_404_when_missing(client: TestClient) -> None:
    response = client.get("/purchase-orders/missing-id")

    assert response.status_code == 404
    assert response.json() == {"detail": "Purchase order not found"}


# --- Submit PO ---


def test_submit_purchase_order_updates_status(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    created = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["BuildRight Inc"]))
    po_id = created.json()["id"]

    submit_response = client.post(f"/purchase-orders/{po_id}/submit")
    detail_response = client.get(f"/purchase-orders/{po_id}")

    assert submit_response.status_code == 200
    data = submit_response.json()
    assert data["id"] == po_id
    assert data["status"] == "SUBMITTED"
    assert "submitted" in data["message"].lower()
    assert data["warnings"] == []
    assert detail_response.json()["status"] == "SUBMITTED"


def test_submit_purchase_order_returns_404_for_unknown_id(client: TestClient) -> None:
    response = client.post("/purchase-orders/does-not-exist/submit")

    assert response.status_code == 404
    assert response.json() == {"detail": "Purchase order not found"}


def test_submit_already_submitted_po_returns_409(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    created = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["ACME Corp"]))
    po_id = created.json()["id"]
    client.post(f"/purchase-orders/{po_id}/submit")

    response = client.post(f"/purchase-orders/{po_id}/submit")

    assert response.status_code == 409
    assert "SUBMITTED" in response.json()["detail"]
    assert "DRAFT" in response.json()["detail"]


# --- Receive PO ---


def test_receive_purchase_order_updates_status(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    created = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["ACME Corp"]))
    po_data = created.json()
    po_id = po_data["id"]
    line_item_id = po_data["line_items"][0]["id"]

    client.post(f"/purchase-orders/{po_id}/submit")
    receive_response = client.post(
        f"/purchase-orders/{po_id}/receive",
        json=_receive_payload(line_item_id, qty=10),
    )
    detail_response = client.get(f"/purchase-orders/{po_id}")

    assert receive_response.status_code == 200
    data = receive_response.json()
    assert data["id"] == po_id
    assert data["status"] == "RECEIVED"
    assert detail_response.json()["status"] == "RECEIVED"


def test_receive_updates_qty_received_on_line_items(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    created = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["ACME Corp"]))
    po_data = created.json()
    po_id = po_data["id"]
    line_item_id = po_data["line_items"][0]["id"]

    client.post(f"/purchase-orders/{po_id}/submit")
    client.post(f"/purchase-orders/{po_id}/receive", json=_receive_payload(line_item_id, qty=7))

    detail = client.get(f"/purchase-orders/{po_id}").json()
    received_item = next(li for li in detail["line_items"] if li["id"] == line_item_id)
    assert received_item["qty_received"] == 7


def test_receive_partial_receipt_includes_warnings(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    created = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["ACME Corp"]))
    po_data = created.json()
    po_id = po_data["id"]
    # Only receive first line item, leave second unreceived
    line_item_id = po_data["line_items"][0]["id"]

    client.post(f"/purchase-orders/{po_id}/submit")
    response = client.post(
        f"/purchase-orders/{po_id}/receive",
        json=_receive_payload(line_item_id, qty=5),
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "RECEIVED"
    assert len(data["warnings"]) > 0
    assert any("SKU-1001" in w or "SKU-1002" in w for w in data["warnings"])


def test_receive_over_qty_ordered_returns_422(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    created = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["ACME Corp"]))
    po_data = created.json()
    po_id = po_data["id"]
    line_item_id = po_data["line_items"][0]["id"]  # qty_ordered = 10

    client.post(f"/purchase-orders/{po_id}/submit")
    response = client.post(
        f"/purchase-orders/{po_id}/receive",
        json=_receive_payload(line_item_id, qty=99),
    )

    assert response.status_code == 422
    assert "Cannot receive" in response.json()["detail"]


def test_receive_wrong_status_returns_409(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    # DRAFT PO — not yet submitted
    created = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["ACME Corp"]))
    po_data = created.json()
    po_id = po_data["id"]
    line_item_id = po_data["line_items"][0]["id"]

    response = client.post(
        f"/purchase-orders/{po_id}/receive",
        json=_receive_payload(line_item_id),
    )

    assert response.status_code == 409
    assert "DRAFT" in response.json()["detail"]
    assert "SUBMITTED" in response.json()["detail"]


def test_receive_purchase_order_returns_404_for_unknown_id(client: TestClient) -> None:
    receive_payload = {
        "received_by": "warehouse.user",
        "line_items": [{"line_item_id": "any-line", "qty_received": 1}],
    }
    response = client.post("/purchase-orders/does-not-exist/receive", json=receive_payload)

    assert response.status_code == 404
    assert response.json() == {"detail": "Purchase order not found"}


def test_receive_wrong_line_item_id_returns_422(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    created = client.post("/purchase-orders", json=_po_payload(seeded_vendor_ids["ACME Corp"]))
    po_id = created.json()["id"]

    client.post(f"/purchase-orders/{po_id}/submit")
    response = client.post(
        f"/purchase-orders/{po_id}/receive",
        json={"received_by": "warehouse", "line_items": [{"line_item_id": "wrong-id", "qty_received": 1}]},
    )

    assert response.status_code == 422
    assert "does not belong" in response.json()["detail"]
