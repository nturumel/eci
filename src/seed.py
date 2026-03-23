from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import PaymentTerms, Vendor

SKU_CATALOG: dict[str, str] = {
    "SKU-1001": "Lumber 2x4",
    "SKU-1002": "Drywall Sheet",
    "SKU-1003": "Copper Pipe",
    "SKU-1004": "Safety Helmet",
    "SKU-1005": "Concrete Mix",
}


def seed_data(db: Session) -> None:
    existing = db.scalar(select(Vendor.id).limit(1))
    if existing is not None:
        return

    vendors = [
        Vendor(
            name="ACME Corp",
            payment_terms=PaymentTerms.NET30,
            category="materials",
            is_active=True,
            credit_limit=500.0,
        ),
        Vendor(
            name="BuildRight Inc",
            payment_terms=PaymentTerms.NET60,
            category="equipment",
            is_active=True,
            credit_limit=2000.0,
        ),
        Vendor(
            name="OldSupplier",
            payment_terms=PaymentTerms.NET30,
            category="materials",
            is_active=False,
        ),
    ]
    db.add_all(vendors)
    db.commit()
