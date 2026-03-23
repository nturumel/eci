from datetime import datetime

from pydantic import BaseModel, ConfigDict

from .models import InvoiceStatus, PaymentTerms, PurchaseOrderStatus


class VendorResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    payment_terms: PaymentTerms
    category: str
    is_active: bool


class POLineItemCreate(BaseModel):
    sku: str
    description: str
    qty_ordered: int
    unit_cost: float


class PurchaseOrderCreate(BaseModel):
    vendor_id: str
    line_items: list[POLineItemCreate]


class POLineItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    sku: str
    description: str
    qty_ordered: int
    qty_received: int
    unit_cost: float


class PurchaseOrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    vendor_id: str
    status: PurchaseOrderStatus
    created_at: datetime
    line_items: list[POLineItemResponse]


class GoodsReceiptLineCreate(BaseModel):
    line_item_id: str
    qty_received: int


class GoodsReceiptCreate(BaseModel):
    received_by: str
    line_items: list[GoodsReceiptLineCreate]


class InvoiceCreate(BaseModel):
    vendor_id: str
    po_id: str
    invoice_number: str
    amount: float


class InvoiceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    vendor_id: str
    po_id: str
    invoice_number: str
    amount: float
    status: InvoiceStatus


class ActionResponse(BaseModel):
    message: str
    id: str
    status: str | None = None
    warnings: list[str] = []


class GLEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    account_code: str
    debit: float
    credit: float
    posted_at: datetime


class VendorExposureResponse(BaseModel):
    vendor_id: str
    vendor_name: str
    open_ap_total: float
    invoice_count: int


class CreditLimitFlag(BaseModel):
    vendor_id: str
    vendor_name: str
    credit_limit: float
    open_ap_total: float
    excess: float
    flagged_at: datetime


class HealthResponse(BaseModel):
    status: str
