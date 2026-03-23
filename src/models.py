from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


class PaymentTerms(str, enum.Enum):
    NET30 = "NET30"
    NET60 = "NET60"


class PurchaseOrderStatus(str, enum.Enum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    RECEIVED = "RECEIVED"
    CLOSED = "CLOSED"


class InvoiceStatus(str, enum.Enum):
    PENDING = "PENDING"
    MATCHED = "MATCHED"
    APPROVED = "APPROVED"
    PAID = "PAID"


def _new_uuid() -> str:
    return str(uuid.uuid4())


class Vendor(Base):
    __tablename__ = "vendors"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_new_uuid)
    name: Mapped[str] = mapped_column(String, nullable=False)
    payment_terms: Mapped[PaymentTerms] = mapped_column(Enum(PaymentTerms), nullable=False)
    category: Mapped[str] = mapped_column(String, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    credit_limit: Mapped[float | None] = mapped_column(Float, nullable=True)

    purchase_orders: Mapped[list[PurchaseOrder]] = relationship(back_populates="vendor")
    invoices: Mapped[list[Invoice]] = relationship(back_populates="vendor")


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_new_uuid)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.id"), nullable=False)
    status: Mapped[PurchaseOrderStatus] = mapped_column(
        Enum(PurchaseOrderStatus), nullable=False, default=PurchaseOrderStatus.DRAFT
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)

    vendor: Mapped[Vendor] = relationship(back_populates="purchase_orders")
    line_items: Mapped[list[POLineItem]] = relationship(back_populates="purchase_order")
    receipts: Mapped[list[GoodsReceipt]] = relationship(back_populates="purchase_order")
    invoices: Mapped[list[Invoice]] = relationship(back_populates="purchase_order")


class POLineItem(Base):
    __tablename__ = "po_line_items"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_new_uuid)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"), nullable=False)
    sku: Mapped[str] = mapped_column(String, nullable=False)
    description: Mapped[str] = mapped_column(String, nullable=False)
    qty_ordered: Mapped[int] = mapped_column(Integer, nullable=False)
    qty_received: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unit_cost: Mapped[float] = mapped_column(Float, nullable=False)

    purchase_order: Mapped[PurchaseOrder] = relationship(back_populates="line_items")
    receipt_lines: Mapped[list[GoodsReceiptLine]] = relationship(back_populates="line_item")


class GoodsReceipt(Base):
    __tablename__ = "goods_receipts"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_new_uuid)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"), nullable=False)
    received_by: Mapped[str] = mapped_column(String, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)

    purchase_order: Mapped[PurchaseOrder] = relationship(back_populates="receipts")
    line_items: Mapped[list[GoodsReceiptLine]] = relationship(back_populates="receipt")


class GoodsReceiptLine(Base):
    __tablename__ = "goods_receipt_lines"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_new_uuid)
    receipt_id: Mapped[str] = mapped_column(ForeignKey("goods_receipts.id"), nullable=False)
    line_item_id: Mapped[str] = mapped_column(ForeignKey("po_line_items.id"), nullable=False)
    qty_received: Mapped[int] = mapped_column(Integer, nullable=False)

    receipt: Mapped[GoodsReceipt] = relationship(back_populates="line_items")
    line_item: Mapped[POLineItem] = relationship(back_populates="receipt_lines")


class Invoice(Base):
    __tablename__ = "invoices"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_new_uuid)
    vendor_id: Mapped[str] = mapped_column(ForeignKey("vendors.id"), nullable=False)
    po_id: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"), nullable=False)
    invoice_number: Mapped[str] = mapped_column(String, nullable=False)
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[InvoiceStatus] = mapped_column(
        Enum(InvoiceStatus), nullable=False, default=InvoiceStatus.PENDING
    )

    vendor: Mapped[Vendor] = relationship(back_populates="invoices")
    purchase_order: Mapped[PurchaseOrder] = relationship(back_populates="invoices")
    gl_entries: Mapped[list[GLEntry]] = relationship(back_populates="invoice")


class GLEntry(Base):
    __tablename__ = "gl_entries"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=_new_uuid)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id"), nullable=False)
    account_code: Mapped[str] = mapped_column(String, nullable=False)
    debit: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    credit: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    posted_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)

    invoice: Mapped[Invoice] = relationship(back_populates="gl_entries")
