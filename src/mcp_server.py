"""
Stateless streamable-HTTP MCP server exposing the P2P API as tools.

Mount into the FastAPI app:
    app.mount("/mcp", mcp.http_app(transport="streamable-http"))
"""

from __future__ import annotations

import sys
from pathlib import Path

from fastmcp import FastMCP
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.database import SessionLocal
from src.models import (
    GLEntry,
    GoodsReceipt,
    GoodsReceiptLine,
    Invoice,
    InvoiceStatus,
    POLineItem,
    PurchaseOrder,
    PurchaseOrderStatus,
    Vendor,
)

mcp: FastMCP = FastMCP("p2p-api")


# ---------------------------------------------------------------------------
# Vendors
# ---------------------------------------------------------------------------


@mcp.tool()
def list_vendors() -> list[dict]:
    """List all active vendors."""
    with SessionLocal() as db:
        vendors = db.scalars(select(Vendor).where(Vendor.is_active.is_(True))).all()
        return [
            {
                "id": v.id,
                "name": v.name,
                "payment_terms": v.payment_terms.value,
                "category": v.category,
                "credit_limit": v.credit_limit,
            }
            for v in vendors
        ]


@mcp.tool()
def get_vendor_exposure(vendor_id: str) -> dict:
    """Return total outstanding AP liability (PENDING/MATCHED/APPROVED invoices) for a vendor."""
    with SessionLocal() as db:
        vendor = db.get(Vendor, vendor_id)
        if vendor is None:
            raise ValueError(f"Vendor {vendor_id} not found")

        row = db.execute(
            select(func.sum(Invoice.amount), func.count(Invoice.id))
            .where(Invoice.vendor_id == vendor_id)
            .where(
                Invoice.status.in_(
                    [InvoiceStatus.PENDING, InvoiceStatus.MATCHED, InvoiceStatus.APPROVED]
                )
            )
        ).one()

        return {
            "vendor_id": vendor.id,
            "vendor_name": vendor.name,
            "open_ap_total": row[0] or 0.0,
            "invoice_count": row[1],
        }


# ---------------------------------------------------------------------------
# Purchase Orders
# ---------------------------------------------------------------------------


@mcp.tool()
def create_purchase_order(
    vendor_id: str,
    line_items: list[dict],
) -> dict:
    """
    Create a DRAFT purchase order.

    line_items: list of {sku, description, qty_ordered, unit_cost}

    Example:
        create_purchase_order(
            vendor_id="...",
            line_items=[{"sku": "SKU-1001", "description": "Lumber 2x4", "qty_ordered": 50, "unit_cost": 12.50}]
        )
    """
    with SessionLocal() as db:
        vendor = db.get(Vendor, vendor_id)
        if vendor is None:
            raise ValueError(f"Vendor {vendor_id} not found")
        if not vendor.is_active:
            raise ValueError(f"Vendor '{vendor.name}' is inactive")
        if not line_items:
            raise ValueError("Must provide at least one line item")

        po = PurchaseOrder(vendor_id=vendor_id, status=PurchaseOrderStatus.DRAFT)
        db.add(po)
        db.flush()

        for item in line_items:
            db.add(
                POLineItem(
                    po_id=po.id,
                    sku=item["sku"],
                    description=item["description"],
                    qty_ordered=item["qty_ordered"],
                    unit_cost=item["unit_cost"],
                )
            )

        db.commit()

        loaded = db.scalar(
            select(PurchaseOrder)
            .where(PurchaseOrder.id == po.id)
            .options(selectinload(PurchaseOrder.line_items))
        )
        assert loaded is not None
        total = sum(li.qty_ordered * li.unit_cost for li in loaded.line_items)
        return {
            "id": loaded.id,
            "vendor_id": loaded.vendor_id,
            "status": loaded.status.value,
            "created_at": loaded.created_at.isoformat(),
            "total_value": total,
            "line_items": [
                {
                    "id": li.id,
                    "sku": li.sku,
                    "description": li.description,
                    "qty_ordered": li.qty_ordered,
                    "unit_cost": li.unit_cost,
                }
                for li in loaded.line_items
            ],
        }


@mcp.tool()
def get_purchase_order(po_id: str) -> dict:
    """Get full PO detail including receipt status per line item."""
    with SessionLocal() as db:
        po = db.scalar(
            select(PurchaseOrder)
            .where(PurchaseOrder.id == po_id)
            .options(selectinload(PurchaseOrder.line_items))
        )
        if po is None:
            raise ValueError(f"Purchase order {po_id} not found")
        return {
            "id": po.id,
            "vendor_id": po.vendor_id,
            "status": po.status.value,
            "created_at": po.created_at.isoformat(),
            "line_items": [
                {
                    "id": li.id,
                    "sku": li.sku,
                    "description": li.description,
                    "qty_ordered": li.qty_ordered,
                    "qty_received": li.qty_received,
                    "unit_cost": li.unit_cost,
                }
                for li in po.line_items
            ],
        }


@mcp.tool()
def submit_purchase_order(po_id: str) -> dict:
    """Submit a DRAFT purchase order for fulfillment."""
    with SessionLocal() as db:
        po = db.scalar(
            select(PurchaseOrder)
            .where(PurchaseOrder.id == po_id)
            .options(selectinload(PurchaseOrder.line_items))
        )
        if po is None:
            raise ValueError(f"Purchase order {po_id} not found")
        if po.status != PurchaseOrderStatus.DRAFT:
            raise ValueError(f"PO is {po.status.value} — only DRAFT orders can be submitted")

        po.status = PurchaseOrderStatus.SUBMITTED
        db.commit()
        total = sum(li.qty_ordered * li.unit_cost for li in po.line_items)
        return {"id": po_id, "status": "SUBMITTED", "total_value": total}


@mcp.tool()
def receive_goods(
    po_id: str,
    received_by: str,
    line_items: list[dict],
) -> dict:
    """
    Record a goods receipt (supports partial receipt).

    line_items: list of {line_item_id, qty_received}
    """
    with SessionLocal() as db:
        po = db.scalar(
            select(PurchaseOrder)
            .where(PurchaseOrder.id == po_id)
            .options(selectinload(PurchaseOrder.line_items))
        )
        if po is None:
            raise ValueError(f"Purchase order {po_id} not found")
        if po.status != PurchaseOrderStatus.SUBMITTED:
            raise ValueError(f"PO is {po.status.value} — can only receive SUBMITTED orders")

        line_map = {item.id: item for item in po.line_items}
        for rl in line_items:
            item = line_map.get(rl["line_item_id"])
            if item is None:
                raise ValueError(f"Line item {rl['line_item_id']} not in PO {po_id}")
            remaining = item.qty_ordered - item.qty_received
            if rl["qty_received"] > remaining:
                raise ValueError(
                    f"Cannot receive {rl['qty_received']} of {item.sku}: only {remaining} remaining"
                )

        receipt = GoodsReceipt(po_id=po.id, received_by=received_by)
        db.add(receipt)
        db.flush()

        for rl in line_items:
            item = line_map[rl["line_item_id"]]
            item.qty_received += rl["qty_received"]
            db.add(
                GoodsReceiptLine(
                    receipt_id=receipt.id,
                    line_item_id=item.id,
                    qty_received=rl["qty_received"],
                )
            )

        po.status = PurchaseOrderStatus.RECEIVED
        db.commit()

        warnings = [
            f"Partial: {item.sku} received {item.qty_received}/{item.qty_ordered}"
            for item in po.line_items
            if item.qty_received < item.qty_ordered
        ]
        return {"id": po_id, "status": "RECEIVED", "warnings": warnings}


# ---------------------------------------------------------------------------
# Invoices
# ---------------------------------------------------------------------------


@mcp.tool()
def create_invoice(
    vendor_id: str,
    po_id: str,
    invoice_number: str,
    amount: float,
) -> dict:
    """Create a PENDING invoice linked to a PO."""
    with SessionLocal() as db:
        po = db.get(PurchaseOrder, po_id)
        if po is None:
            raise ValueError(f"Purchase order {po_id} not found")
        if po.vendor_id != vendor_id:
            raise ValueError("Invoice vendor does not match PO vendor")
        if amount <= 0:
            raise ValueError("Invoice amount must be > 0")

        invoice = Invoice(
            vendor_id=vendor_id,
            po_id=po_id,
            invoice_number=invoice_number,
            amount=amount,
            status=InvoiceStatus.PENDING,
        )
        db.add(invoice)
        db.commit()
        db.refresh(invoice)
        return {
            "id": invoice.id,
            "vendor_id": invoice.vendor_id,
            "po_id": invoice.po_id,
            "invoice_number": invoice.invoice_number,
            "amount": invoice.amount,
            "status": invoice.status.value,
        }


@mcp.tool()
def match_invoice(invoice_id: str) -> dict:
    """Run 3-way match: invoice vs PO vs goods receipt."""
    with SessionLocal() as db:
        invoice = db.get(Invoice, invoice_id)
        if invoice is None:
            raise ValueError(f"Invoice {invoice_id} not found")
        if invoice.status != InvoiceStatus.PENDING:
            raise ValueError(f"Invoice is {invoice.status.value} — only PENDING invoices can be matched")

        po = db.scalar(
            select(PurchaseOrder)
            .where(PurchaseOrder.id == invoice.po_id)
            .options(selectinload(PurchaseOrder.line_items))
        )
        if po is None:
            raise ValueError(f"PO {invoice.po_id} not found")

        received_value = sum(li.qty_received * li.unit_cost for li in po.line_items)
        if received_value == 0:
            raise ValueError(f"No goods received for PO {invoice.po_id} — receipt required before match")
        if invoice.amount > received_value:
            raise ValueError(
                f"3-way match failed: invoice ${invoice.amount:.2f} > received goods ${received_value:.2f}"
            )

        invoice.status = InvoiceStatus.MATCHED
        db.commit()

        warnings = [
            f"Partial receipt pending: {li.sku} {li.qty_received}/{li.qty_ordered} units"
            for li in po.line_items
            if li.qty_received < li.qty_ordered
        ]
        return {"id": invoice_id, "status": "MATCHED", "received_value": received_value, "warnings": warnings}


@mcp.tool()
def approve_invoice(invoice_id: str) -> dict:
    """Approve a MATCHED invoice and post GL entries."""
    with SessionLocal() as db:
        invoice = db.get(Invoice, invoice_id)
        if invoice is None:
            raise ValueError(f"Invoice {invoice_id} not found")
        if invoice.status != InvoiceStatus.MATCHED:
            raise ValueError(f"Invoice is {invoice.status.value} — only MATCHED invoices can be approved")

        vendor = db.get(Vendor, invoice.vendor_id)
        if vendor is None:
            raise ValueError("Invoice vendor not found")

        expense_account = f"EXPENSE_{vendor.category.upper()}"
        db.add(GLEntry(invoice_id=invoice.id, account_code="AP_CONTROL", debit=invoice.amount, credit=0.0))
        db.add(GLEntry(invoice_id=invoice.id, account_code=expense_account, debit=0.0, credit=invoice.amount))

        invoice.status = InvoiceStatus.APPROVED
        db.commit()

        return {
            "id": invoice_id,
            "status": "APPROVED",
            "gl_entries": [
                {"account": "AP_CONTROL", "debit": invoice.amount, "credit": 0.0},
                {"account": expense_account, "debit": 0.0, "credit": invoice.amount},
            ],
        }
