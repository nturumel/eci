from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timezone
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from .database import Base, SessionLocal, engine, get_db
from .models import (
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
from .schemas import (
    ActionResponse,
    CreditLimitFlag,
    GoodsReceiptCreate,
    HealthResponse,
    InvoiceCreate,
    InvoiceResponse,
    PurchaseOrderCreate,
    PurchaseOrderResponse,
    VendorExposureResponse,
    VendorResponse,
)
from .mcp_server import mcp
from .seed import seed_data

logger = logging.getLogger("p2p.api")

# In-memory store for credit-limit flags (populated by background task)
CREDIT_LIMIT_FLAGS: list[CreditLimitFlag] = []


class _MCPDelegate:
    """ASGI proxy that delegates to a fresh MCP app created each lifespan."""

    def __init__(self) -> None:
        self._delegate: object | None = None

    async def __call__(self, scope: object, receive: object, send: object) -> None:
        if self._delegate is not None:
            await self._delegate(scope, receive, send)  # type: ignore[operator]


_mcp_delegate = _MCPDelegate()


def _setup_logging() -> None:
    if logger.handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


async def _credit_limit_monitor() -> None:
    """Periodically flag vendors whose open AP exceeds their credit limit."""
    while True:
        await asyncio.sleep(30)
        db = SessionLocal()
        try:
            vendors = db.scalars(
                select(Vendor).where(Vendor.credit_limit.isnot(None))
            ).all()
            new_flags: list[CreditLimitFlag] = []
            for vendor in vendors:
                row = db.execute(
                    select(func.sum(Invoice.amount), func.count(Invoice.id))
                    .where(Invoice.vendor_id == vendor.id)
                    .where(
                        Invoice.status.in_(
                            [InvoiceStatus.PENDING, InvoiceStatus.MATCHED, InvoiceStatus.APPROVED]
                        )
                    )
                ).one()
                open_ap = row[0] or 0.0
                if open_ap > vendor.credit_limit:  # type: ignore[operator]
                    new_flags.append(
                        CreditLimitFlag(
                            vendor_id=vendor.id,
                            vendor_name=vendor.name,
                            credit_limit=vendor.credit_limit,  # type: ignore[arg-type]
                            open_ap_total=open_ap,
                            excess=open_ap - vendor.credit_limit,  # type: ignore[operator]
                            flagged_at=datetime.now(timezone.utc),
                        )
                    )
            CREDIT_LIMIT_FLAGS.clear()
            CREDIT_LIMIT_FLAGS.extend(new_flags)
        finally:
            db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001
    _setup_logging()
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_data(db)
    finally:
        db.close()
    monitor_task = asyncio.create_task(_credit_limit_monitor())
    # Create a fresh MCP ASGI app each lifespan so its session manager can restart
    _mcp_app = mcp.http_app(transport="streamable-http", stateless_http=True)
    _mcp_delegate._delegate = _mcp_app
    async with _mcp_app.lifespan(_mcp_app):
        yield
    _mcp_delegate._delegate = None
    monitor_task.cancel()


app = FastAPI(title="Purchase-to-Pay API", lifespan=lifespan)
DBSession = Annotated[Session, Depends(get_db)]

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def observability_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    client_id = request.headers.get("X-Client-ID", "unknown")
    start = time.perf_counter()
    response: Response | None = None
    status_code = 500

    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        timestamp = datetime.now(UTC).isoformat()
        logger.info(
            (
                '{"timestamp":"%s","event":"http_request","request_id":"%s",'
                '"client_id":"%s","method":"%s","path":"%s","status_code":%d,"latency_ms":%.2f}'
            ),
            timestamp,
            request_id,
            client_id,
            request.method,
            request.url.path,
            status_code,
            elapsed_ms,
        )
        if response is not None:
            response.headers["X-Request-ID"] = request_id
            response.headers["X-Client-ID"] = client_id


@app.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok")


@app.get("/vendors", response_model=list[VendorResponse])
def list_active_vendors(db: DBSession) -> list[Vendor]:
    vendors = db.scalars(select(Vendor).where(Vendor.is_active.is_(True))).all()
    return list(vendors)


@app.get("/vendors/{id}", response_model=VendorResponse)
def get_vendor(id: str, db: DBSession) -> Vendor:
    vendor = db.get(Vendor, id)
    if vendor is None:
        raise HTTPException(status_code=404, detail="Vendor not found")
    return vendor


@app.post("/purchase-orders", response_model=PurchaseOrderResponse)
def create_purchase_order(
    payload: PurchaseOrderCreate, db: DBSession
) -> PurchaseOrder:
    vendor = db.get(Vendor, payload.vendor_id)
    if vendor is None:
        raise HTTPException(status_code=404, detail="Vendor not found")
    if not vendor.is_active:
        raise HTTPException(
            status_code=422,
            detail=f"Vendor '{vendor.name}' is inactive and cannot receive new purchase orders",
        )
    if not payload.line_items:
        raise HTTPException(status_code=422, detail="Purchase order must have at least one line item")

    po = PurchaseOrder(vendor_id=payload.vendor_id, status=PurchaseOrderStatus.DRAFT)
    db.add(po)
    db.flush()

    for item in payload.line_items:
        db.add(
            POLineItem(
                po_id=po.id,
                sku=item.sku,
                description=item.description,
                qty_ordered=item.qty_ordered,
                unit_cost=item.unit_cost,
            )
        )

    db.commit()
    db.refresh(po)
    loaded_po = db.scalar(
        select(PurchaseOrder)
        .where(PurchaseOrder.id == po.id)
        .options(selectinload(PurchaseOrder.line_items))
    )
    if loaded_po is None:
        raise HTTPException(status_code=500, detail="Failed to create purchase order")
    return loaded_po


@app.get("/purchase-orders/{id}", response_model=PurchaseOrderResponse)
def get_purchase_order(id: str, db: DBSession) -> PurchaseOrder:
    po = db.scalar(
        select(PurchaseOrder)
        .where(PurchaseOrder.id == id)
        .options(selectinload(PurchaseOrder.line_items))
    )
    if po is None:
        raise HTTPException(status_code=404, detail="Purchase order not found")
    return po


@app.post("/purchase-orders/{id}/submit", response_model=ActionResponse)
def submit_purchase_order(id: str, db: DBSession) -> ActionResponse:
    po = db.scalar(
        select(PurchaseOrder)
        .where(PurchaseOrder.id == id)
        .options(selectinload(PurchaseOrder.line_items))
    )
    if po is None:
        raise HTTPException(status_code=404, detail="Purchase order not found")
    if po.status != PurchaseOrderStatus.DRAFT:
        raise HTTPException(
            status_code=409,
            detail=f"Purchase order is in {po.status.value} status — only DRAFT orders can be submitted",
        )
    po.status = PurchaseOrderStatus.SUBMITTED
    db.commit()
    total = sum(item.qty_ordered * item.unit_cost for item in po.line_items)
    n = len(po.line_items)
    return ActionResponse(
        message=f"Purchase order submitted — {n} line item{'s' if n != 1 else ''}, total value ${total:.2f}",
        id=id,
        status="SUBMITTED",
    )


@app.post("/purchase-orders/{id}/receive", response_model=ActionResponse)
def receive_purchase_order(
    id: str, payload: GoodsReceiptCreate, db: DBSession
) -> ActionResponse:
    po = db.scalar(
        select(PurchaseOrder)
        .where(PurchaseOrder.id == id)
        .options(selectinload(PurchaseOrder.line_items))
    )
    if po is None:
        raise HTTPException(status_code=404, detail="Purchase order not found")
    if po.status != PurchaseOrderStatus.SUBMITTED:
        raise HTTPException(
            status_code=409,
            detail=f"Purchase order is in {po.status.value} status — can only receive goods for SUBMITTED orders",
        )

    line_map = {item.id: item for item in po.line_items}
    for receipt_line in payload.line_items:
        item = line_map.get(receipt_line.line_item_id)
        if item is None:
            raise HTTPException(
                status_code=422,
                detail=f"Line item {receipt_line.line_item_id} does not belong to purchase order {id}",
            )
        if receipt_line.qty_received <= 0:
            raise HTTPException(status_code=422, detail="qty_received must be greater than 0")
        remaining = item.qty_ordered - item.qty_received
        if receipt_line.qty_received > remaining:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Cannot receive {receipt_line.qty_received} units of {item.sku} — "
                    f"{item.qty_ordered} ordered, {item.qty_received} already received, "
                    f"{remaining} remaining"
                ),
            )

    receipt = GoodsReceipt(po_id=po.id, received_by=payload.received_by)
    db.add(receipt)
    db.flush()

    for receipt_line in payload.line_items:
        item = line_map[receipt_line.line_item_id]
        item.qty_received += receipt_line.qty_received
        db.add(GoodsReceiptLine(
            receipt_id=receipt.id,
            line_item_id=item.id,
            qty_received=receipt_line.qty_received,
        ))

    po.status = PurchaseOrderStatus.RECEIVED
    db.commit()

    warnings = [
        f"Partial receipt: {item.sku} received {item.qty_received} of {item.qty_ordered} ordered units"
        for item in po.line_items
        if item.qty_received < item.qty_ordered
    ]
    recv_total = sum(item.qty_received for item in po.line_items)
    ordered_total = sum(item.qty_ordered for item in po.line_items)
    n = len(po.line_items)
    if warnings:
        message = (
            f"Goods receipt recorded — partial receipt "
            f"({recv_total} of {ordered_total} units across {n} line item{'s' if n != 1 else ''})"
        )
    else:
        message = f"Goods receipt recorded — all {ordered_total} units received across {n} line item{'s' if n != 1 else ''}"

    return ActionResponse(message=message, id=id, status="RECEIVED", warnings=warnings)


@app.post("/invoices", response_model=InvoiceResponse)
def create_invoice(payload: InvoiceCreate, db: DBSession) -> Invoice:
    po = db.get(PurchaseOrder, payload.po_id)
    if po is None:
        raise HTTPException(status_code=404, detail="Purchase order not found")
    if po.vendor_id != payload.vendor_id:
        raise HTTPException(
            status_code=422,
            detail="Invoice vendor does not match purchase order vendor",
        )
    if payload.amount <= 0:
        raise HTTPException(status_code=422, detail="Invoice amount must be greater than zero")

    invoice = Invoice(
        vendor_id=payload.vendor_id,
        po_id=payload.po_id,
        invoice_number=payload.invoice_number,
        amount=payload.amount,
        status=InvoiceStatus.PENDING,
    )
    db.add(invoice)
    db.commit()
    db.refresh(invoice)
    return invoice


@app.post("/invoices/{id}/match", response_model=ActionResponse)
def match_invoice(id: str, db: DBSession) -> ActionResponse:
    invoice = db.get(Invoice, id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    if invoice.status != InvoiceStatus.PENDING:
        raise HTTPException(
            status_code=409,
            detail=f"Invoice is in {invoice.status.value} status — only PENDING invoices can be matched",
        )

    po = db.scalar(
        select(PurchaseOrder)
        .where(PurchaseOrder.id == invoice.po_id)
        .options(selectinload(PurchaseOrder.line_items))
    )
    if po is None:
        raise HTTPException(status_code=422, detail=f"Linked purchase order {invoice.po_id} not found")

    received_value = sum(item.qty_received * item.unit_cost for item in po.line_items)

    if received_value == 0:
        raise HTTPException(
            status_code=422,
            detail=f"No goods have been received for PO {invoice.po_id} — 3-way match requires at least a partial receipt",
        )
    if invoice.amount > received_value:
        raise HTTPException(
            status_code=422,
            detail=(
                f"3-way match failed — invoice amount ${invoice.amount:.2f} exceeds "
                f"received goods value ${received_value:.2f}"
            ),
        )

    invoice.status = InvoiceStatus.MATCHED
    db.commit()

    warnings = [
        (
            f"Partial receipt pending: {item.sku} received {item.qty_received} of {item.qty_ordered} units "
            f"(${item.qty_received * item.unit_cost:.2f} of ${item.qty_ordered * item.unit_cost:.2f})"
        )
        for item in po.line_items
        if item.qty_received < item.qty_ordered
    ]

    if warnings:
        message = f"Invoice matched with warnings — partial receipt pending on PO {invoice.po_id}"
    else:
        message = f"3-way match passed — invoice ${invoice.amount:.2f} \u2264 received goods value ${received_value:.2f}"

    return ActionResponse(message=message, id=id, status="MATCHED", warnings=warnings)


@app.post("/invoices/{id}/approve", response_model=ActionResponse)
def approve_invoice(id: str, db: DBSession) -> ActionResponse:
    invoice = db.get(Invoice, id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    if invoice.status != InvoiceStatus.MATCHED:
        raise HTTPException(
            status_code=409,
            detail=f"Invoice is in {invoice.status.value} status — only MATCHED invoices can be approved",
        )

    vendor = db.get(Vendor, invoice.vendor_id)
    if vendor is None:
        raise HTTPException(status_code=422, detail="Invoice vendor record not found")

    expense_account = f"EXPENSE_{vendor.category.upper()}"
    db.add(GLEntry(invoice_id=invoice.id, account_code="AP_CONTROL", debit=invoice.amount, credit=0.0))
    db.add(GLEntry(invoice_id=invoice.id, account_code=expense_account, debit=0.0, credit=invoice.amount))

    invoice.status = InvoiceStatus.APPROVED
    db.commit()

    return ActionResponse(
        message=(
            f"Invoice approved — GL entries posted: "
            f"debit AP_CONTROL ${invoice.amount:.2f}, credit {expense_account} ${invoice.amount:.2f}"
        ),
        id=id,
        status="APPROVED",
    )


@app.get("/vendors/{id}/exposure", response_model=VendorExposureResponse)
def get_vendor_exposure(id: str, db: DBSession) -> VendorExposureResponse:
    vendor = db.get(Vendor, id)
    if vendor is None:
        raise HTTPException(status_code=404, detail="Vendor not found")

    row = db.execute(
        select(func.sum(Invoice.amount), func.count(Invoice.id))
        .where(Invoice.vendor_id == id)
        .where(
            Invoice.status.in_(
                [InvoiceStatus.PENDING, InvoiceStatus.MATCHED, InvoiceStatus.APPROVED]
            )
        )
    ).one()

    return VendorExposureResponse(
        vendor_id=vendor.id,
        vendor_name=vendor.name,
        open_ap_total=row[0] or 0.0,
        invoice_count=row[1],
    )


@app.get("/admin/credit-limit-flags", response_model=list[CreditLimitFlag])
def list_credit_limit_flags() -> list[CreditLimitFlag]:
    return CREDIT_LIMIT_FLAGS


# Mount MCP server at / — stateless streamable-HTTP transport (delegates to per-lifespan instance)
app.mount("/", _mcp_delegate)
