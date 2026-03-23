from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.models import GLEntry


def _create_submitted_po(client: TestClient, vendor_id: str) -> str:
    po_payload = {
        "vendor_id": vendor_id,
        "line_items": [
            {
                "sku": "SKU-1003",
                "description": "Copper Pipe",
                "qty_ordered": 5,
                "unit_cost": 20.0,
            }
        ],
    }
    po_id = client.post("/purchase-orders", json=po_payload).json()["id"]
    client.post(f"/purchase-orders/{po_id}/submit")
    return po_id


def _create_received_po(client: TestClient, vendor_id: str, qty_receive: int = 5) -> tuple[str, str]:
    """Returns (po_id, line_item_id)."""
    po_payload = {
        "vendor_id": vendor_id,
        "line_items": [
            {
                "sku": "SKU-1003",
                "description": "Copper Pipe",
                "qty_ordered": 5,
                "unit_cost": 20.0,
            }
        ],
    }
    po_resp = client.post("/purchase-orders", json=po_payload).json()
    po_id = po_resp["id"]
    line_item_id = po_resp["line_items"][0]["id"]
    client.post(f"/purchase-orders/{po_id}/submit")
    client.post(
        f"/purchase-orders/{po_id}/receive",
        json={"received_by": "warehouse", "line_items": [{"line_item_id": line_item_id, "qty_received": qty_receive}]},
    )
    return po_id, line_item_id


def _create_invoice(client: TestClient, vendor_id: str, po_id: str, amount: float = 100.0) -> str:
    payload = {
        "vendor_id": vendor_id,
        "po_id": po_id,
        "invoice_number": "INV-TEST",
        "amount": amount,
    }
    return client.post("/invoices", json=payload).json()["id"]


# --- Create Invoice ---


def test_create_invoice_returns_pending_status(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["ACME Corp"]
    po_id, _ = _create_received_po(client, vendor_id)
    payload = {
        "vendor_id": vendor_id,
        "po_id": po_id,
        "invoice_number": "INV-1001",
        "amount": 100.0,
    }

    response = client.post("/invoices", json=payload)

    assert response.status_code == 200
    data = response.json()
    assert data["vendor_id"] == vendor_id
    assert data["po_id"] == po_id
    assert data["invoice_number"] == "INV-1001"
    assert data["status"] == "PENDING"


def test_create_invoice_nonexistent_po_returns_404(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    payload = {
        "vendor_id": seeded_vendor_ids["ACME Corp"],
        "po_id": "nonexistent-po",
        "invoice_number": "INV-X",
        "amount": 100.0,
    }
    response = client.post("/invoices", json=payload)

    assert response.status_code == 404
    assert response.json() == {"detail": "Purchase order not found"}


def test_create_invoice_mismatched_vendor_returns_422(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    acme_id = seeded_vendor_ids["ACME Corp"]
    buildright_id = seeded_vendor_ids["BuildRight Inc"]
    po_id, _ = _create_received_po(client, acme_id)

    payload = {
        "vendor_id": buildright_id,  # wrong vendor
        "po_id": po_id,
        "invoice_number": "INV-MISMATCH",
        "amount": 50.0,
    }
    response = client.post("/invoices", json=payload)

    assert response.status_code == 422
    assert "vendor" in response.json()["detail"].lower()


def test_create_invoice_zero_amount_returns_422(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["ACME Corp"]
    po_id, _ = _create_received_po(client, vendor_id)
    payload = {"vendor_id": vendor_id, "po_id": po_id, "invoice_number": "INV-ZERO", "amount": 0.0}

    response = client.post("/invoices", json=payload)

    assert response.status_code == 422
    assert "greater than zero" in response.json()["detail"]


# --- Match Invoice ---


def test_match_invoice_transitions_status(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["BuildRight Inc"]
    po_id, _ = _create_received_po(client, vendor_id)  # 5 units × $20 = $100 received
    invoice_id = _create_invoice(client, vendor_id, po_id, amount=100.0)

    response = client.post(f"/invoices/{invoice_id}/match")

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == invoice_id
    assert data["status"] == "MATCHED"
    assert data["warnings"] == []
    assert "3-way match passed" in data["message"]


def test_match_invoice_returns_404_for_unknown_id(client: TestClient) -> None:
    response = client.post("/invoices/not-found/match")

    assert response.status_code == 404
    assert response.json() == {"detail": "Invoice not found"}


def test_match_invoice_with_no_receipt_returns_422(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["ACME Corp"]
    po_id = _create_submitted_po(client, vendor_id)  # SUBMITTED, no receipt
    invoice_id = _create_invoice(client, vendor_id, po_id, amount=50.0)

    response = client.post(f"/invoices/{invoice_id}/match")

    assert response.status_code == 422
    assert "No goods have been received" in response.json()["detail"]


def test_match_invoice_amount_exceeds_received_value_returns_422(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["ACME Corp"]
    po_id, _ = _create_received_po(client, vendor_id)  # 5 units × $20 = $100 received
    invoice_id = _create_invoice(client, vendor_id, po_id, amount=150.0)  # over $100

    response = client.post(f"/invoices/{invoice_id}/match")

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "3-way match failed" in detail
    assert "150.00" in detail
    assert "100.00" in detail


def test_match_invoice_partial_receipt_returns_200_with_warnings(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["ACME Corp"]
    # PO: 5 units × $20. Only receive 3.
    po_id, _ = _create_received_po(client, vendor_id, qty_receive=3)  # $60 received
    invoice_id = _create_invoice(client, vendor_id, po_id, amount=60.0)

    response = client.post(f"/invoices/{invoice_id}/match")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "MATCHED"
    assert len(data["warnings"]) > 0
    assert any("Partial receipt pending" in w for w in data["warnings"])


def test_match_invoice_already_matched_returns_409(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["ACME Corp"]
    po_id, _ = _create_received_po(client, vendor_id)
    invoice_id = _create_invoice(client, vendor_id, po_id, amount=100.0)
    client.post(f"/invoices/{invoice_id}/match")  # first match succeeds

    response = client.post(f"/invoices/{invoice_id}/match")  # second match

    assert response.status_code == 409
    assert "MATCHED" in response.json()["detail"]
    assert "PENDING" in response.json()["detail"]


# --- Approve Invoice ---


def test_approve_invoice_transitions_status(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["ACME Corp"]
    po_id, _ = _create_received_po(client, vendor_id)
    invoice_id = _create_invoice(client, vendor_id, po_id, amount=100.0)
    client.post(f"/invoices/{invoice_id}/match")  # must match first

    response = client.post(f"/invoices/{invoice_id}/approve")

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == invoice_id
    assert data["status"] == "APPROVED"
    assert "GL entries posted" in data["message"]
    assert data["warnings"] == []


def test_approve_invoice_returns_404_for_unknown_id(client: TestClient) -> None:
    response = client.post("/invoices/not-found/approve")

    assert response.status_code == 404
    assert response.json() == {"detail": "Invoice not found"}


def test_approve_invoice_unmatched_returns_409(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["ACME Corp"]
    po_id, _ = _create_received_po(client, vendor_id)
    invoice_id = _create_invoice(client, vendor_id, po_id, amount=100.0)
    # Do NOT match — attempt to approve directly from PENDING

    response = client.post(f"/invoices/{invoice_id}/approve")

    assert response.status_code == 409
    assert "PENDING" in response.json()["detail"]
    assert "MATCHED" in response.json()["detail"]


def test_approve_invoice_generates_gl_entries(
    client: TestClient, db_session: Session, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["ACME Corp"]  # category: materials
    po_id, _ = _create_received_po(client, vendor_id)
    invoice_id = _create_invoice(client, vendor_id, po_id, amount=100.0)
    client.post(f"/invoices/{invoice_id}/match")
    client.post(f"/invoices/{invoice_id}/approve")

    gl_entries = db_session.scalars(
        select(GLEntry).where(GLEntry.invoice_id == invoice_id)
    ).all()

    assert len(gl_entries) == 2
    debit_entry = next(e for e in gl_entries if e.account_code == "AP_CONTROL")
    credit_entry = next(e for e in gl_entries if e.account_code == "EXPENSE_MATERIALS")
    assert debit_entry.debit == 100.0
    assert debit_entry.credit == 0.0
    assert credit_entry.credit == 100.0
    assert credit_entry.debit == 0.0


def test_approve_invoice_gl_message_reflects_vendor_category(
    client: TestClient, seeded_vendor_ids: dict[str, str]
) -> None:
    vendor_id = seeded_vendor_ids["BuildRight Inc"]  # category: equipment
    po_id, _ = _create_received_po(client, vendor_id)
    invoice_id = _create_invoice(client, vendor_id, po_id, amount=100.0)
    client.post(f"/invoices/{invoice_id}/match")

    response = client.post(f"/invoices/{invoice_id}/approve")

    assert response.status_code == 200
    assert "EXPENSE_EQUIPMENT" in response.json()["message"]
