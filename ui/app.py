from __future__ import annotations

import json
import uuid
from typing import Any

import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.database import Base, SessionLocal, engine
from src.models import Vendor
from src.seed import seed_data
from ui.api_client import ApiCallResult, call_api

st.set_page_config(page_title="P2P API Debug Playground", page_icon="🧪", layout="wide")


def render_result(result: ApiCallResult) -> None:
    st.subheader("Response Inspector")
    if result.error:
        st.error(f"Request failed: {result.error}")
        st.caption(f"{result.method} {result.url} in {result.elapsed_ms:.1f} ms")
        return

    status = result.status_code or 0
    if status >= 400:
        st.error(f"HTTP {status} in {result.elapsed_ms:.1f} ms")
    else:
        st.success(f"HTTP {status} in {result.elapsed_ms:.1f} ms")

    left, right = st.columns(2)
    with left:
        st.markdown("**Request**")
        st.code(f"{result.method} {result.url}")
        st.json({"headers": result.request_headers, "body": result.request_body})
    with right:
        st.markdown("**Response**")
        if result.response_json is not None:
            st.json(result.response_json)
        else:
            st.code(result.response_text or "(empty response body)")
        st.json({"headers": result.response_headers})


def parse_json_input(
    label: str, default_payload: dict[str, Any], key: str
) -> dict[str, Any] | None:
    raw = st.text_area(
        label,
        value=json.dumps(default_payload, indent=2),
        height=190,
        key=key,
    )
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        st.error(f"Invalid JSON: {exc}")
        return None
    if not isinstance(payload, dict):
        st.error("Payload must be a JSON object.")
        return None
    return payload


st.title("P2P API Endpoint Playground")
st.caption("Debug endpoints quickly with request/response visibility and correlation headers.")

st.divider()


def _ensure_db_seeded() -> None:
    Base.metadata.create_all(bind=engine)
    db: Session = SessionLocal()
    try:
        seed_data(db)
    finally:
        db.close()


def _get_vendor_id(*, is_active: bool) -> str | None:
    db: Session = SessionLocal()
    try:
        stmt = select(Vendor.id).where(Vendor.is_active.is_(is_active))
        return db.scalar(stmt)
    finally:
        db.close()


def _missing_vendor_id() -> str:
    return str(uuid.uuid4())


def _summarize_api_call(result: ApiCallResult) -> str:
    if result.error:
        return result.error
    if isinstance(result.response_json, dict):
        if "message" in result.response_json:
            return str(result.response_json["message"])
        if "detail" in result.response_json:
            return str(result.response_json["detail"])
    if result.response_text:
        # Keep UI compact; API error payloads are usually short anyway.
        return result.response_text[:200]
    return "(empty response)"


def _render_compact_step(
    *,
    label: str,
    result: ApiCallResult,
    expected_statuses: set[int] | None,
) -> None:
    actual = result.status_code
    expected = sorted(expected_statuses) if expected_statuses is not None else None

    matched_expected = expected_statuses is None or actual in expected_statuses
    is_error_status = actual is not None and actual >= 400

    if not matched_expected:
        st.error(f"{label}: FAIL (expected {expected}, got {actual})")
    elif is_error_status:
        st.warning(f"{label}: Expected error observed (HTTP {actual})")
    else:
        st.success(f"{label}: OK (HTTP {actual})")

    request_id = result.response_headers.get("X-Request-ID")
    client_id = result.request_headers.get("X-Client-ID")
    st.caption(
        " ".join(
            [
                f"client_id={client_id or '-'}",
                f"request_id={request_id or '-'}",
                f"latency_ms={result.elapsed_ms:.1f}",
            ]
        )
    )
    st.caption(f"summary: {_summarize_api_call(result)}")

    with st.expander("Details (request/response)"):
        st.json(
            {
                "request": {
                    "method": result.method,
                    "url": result.url,
                    "headers": result.request_headers,
                    "body": result.request_body,
                },
                "response": {
                    "status_code": result.status_code,
                    "headers": result.response_headers,
                    "json": result.response_json,
                    "text": result.response_text,
                },
            }
        )


def _run_step(
    *,
    base_url: str,
    client_id: str,
    timeout: float,
    label: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None,
    expected_statuses: set[int] | None,
) -> ApiCallResult:
    result = call_api(
        base_url=base_url,
        path=path,
        method=method,
        payload=payload,
        client_id=client_id,
        timeout=timeout,
    )
    _store_result(result, source=label)
    _render_compact_step(label=label, result=result, expected_statuses=expected_statuses)
    return result


def _store_result(result: ApiCallResult, *, source: str) -> None:
    st.session_state["last_result"] = result
    st.session_state["last_result_source"] = source
    st.session_state["last_result_seq"] = int(st.session_state.get("last_result_seq", 0)) + 1


def _execute_call(
    *,
    source: str,
    base_url: str,
    path: str,
    method: str,
    client_id: str,
    timeout: float,
    payload: dict[str, Any] | None = None,
    store_as_last: bool = True,
) -> ApiCallResult:
    result = call_api(
        base_url=base_url,
        path=path,
        method=method,
        payload=payload,
        client_id=client_id,
        timeout=timeout,
    )
    if store_as_last:
        _store_result(result, source=source)
    return result


def _render_latest_result_inline() -> None:
    if "last_result" not in st.session_state:
        return
    st.divider()
    st.markdown("### Latest response")
    seq = st.session_state.get("last_result_seq", 0)
    source = st.session_state.get("last_result_source", "unknown")
    st.caption(f"Update #{seq} from: {source}")
    render_result(st.session_state["last_result"])


def _run_happy_path_scenario(*, base_url: str, client_id: str, timeout: float) -> None:
    st.subheader("Happy Path Scenario")
    st.write("PO create -> submit -> receive -> invoice create -> match -> approve")

    _ensure_db_seeded()
    vendor_id = _get_vendor_id(is_active=True)
    if not vendor_id:
        st.error(
            "No active vendor found in DB. Start the API once to seed data, or check `p2p.db`."
        )
        return

    line_items = [{"sku": "SKU-1001", "description": "Lumber", "qty_ordered": 10, "unit_cost": 2.5}]
    po_payload = {"vendor_id": vendor_id, "line_items": line_items}

    create_po = _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="1) Create PO (DRAFT)",
        method="POST",
        path="/purchase-orders",
        payload=po_payload,
        expected_statuses={200},
    )
    if not isinstance(create_po.response_json, dict):
        return
    po_id = str(create_po.response_json["id"])
    created_line_item_id = str(create_po.response_json["line_items"][0]["id"])
    qty_ordered = int(create_po.response_json["line_items"][0]["qty_ordered"])
    unit_cost = float(create_po.response_json["line_items"][0]["unit_cost"])

    submit_po = _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="2) Submit PO",
        method="POST",
        path=f"/purchase-orders/{po_id}/submit",
        payload=None,
        expected_statuses={200},
    )
    if not isinstance(submit_po.response_json, dict):
        return

    receive_payload = {
        "received_by": "warehouse-user",
        "line_items": [{"line_item_id": created_line_item_id, "qty_received": qty_ordered}],
    }
    _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="3) Receive goods (complete receipt)",
        method="POST",
        path=f"/purchase-orders/{po_id}/receive",
        payload=receive_payload,
        expected_statuses={200},
    )

    received_value = qty_ordered * unit_cost
    invoice_payload = {
        "vendor_id": vendor_id,
        "po_id": po_id,
        "invoice_number": "INV-SCENARIO-001",
        "amount": received_value,
    }
    create_invoice = _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="4) Create invoice (PENDING)",
        method="POST",
        path="/invoices",
        payload=invoice_payload,
        expected_statuses={200},
    )
    if not isinstance(create_invoice.response_json, dict):
        return
    invoice_id = str(create_invoice.response_json["id"])

    _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="5) Match invoice",
        method="POST",
        path=f"/invoices/{invoice_id}/match",
        payload=None,
        expected_statuses={200},
    )
    approve_result = _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="6) Approve invoice",
        method="POST",
        path=f"/invoices/{invoice_id}/approve",
        payload=None,
        expected_statuses={200},
    )
    if isinstance(approve_result.response_json, dict):
        st.info(
            "Scenario finished. Final response status="
            f"{approve_result.response_json.get('status')}"
        )


def _run_vendor_bad_paths(*, base_url: str, client_id: str, timeout: float) -> None:
    st.subheader("Vendor Guardrails (Bad Paths)")

    _ensure_db_seeded()
    active_vendor_id = _get_vendor_id(is_active=True)
    inactive_vendor_id = _get_vendor_id(is_active=False)

    if not active_vendor_id:
        st.error("No active vendor found in DB. Seed `p2p.db` or start the API once.")
        return

    line_items = [{"sku": "SKU-1001", "description": "Lumber", "qty_ordered": 5, "unit_cost": 2.5}]

    st.markdown("### Inactive vendor -> expect 422")
    if inactive_vendor_id is None:
        st.warning("No inactive vendor found in DB.")
    else:
        _run_step(
            base_url=base_url,
            client_id=client_id,
            timeout=timeout,
            label="Create PO with inactive vendor",
            method="POST",
            path="/purchase-orders",
            payload={"vendor_id": inactive_vendor_id, "line_items": line_items},
            expected_statuses={422},
        )

    st.markdown("### Missing vendor -> expect 404")
    _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="Create PO with missing vendor",
        method="POST",
        path="/purchase-orders",
        payload={"vendor_id": _missing_vendor_id(), "line_items": line_items},
        expected_statuses={404},
    )


def _run_validation_and_conflict_paths(*, base_url: str, client_id: str, timeout: float) -> None:
    st.subheader("Validation & Conflict Paths (Bad Paths)")
    st.write("Covers 422 payload validation + 409 status transition conflicts.")

    _ensure_db_seeded()
    vendor_id = _get_vendor_id(is_active=True)
    if not vendor_id:
        st.error("No active vendor found in DB. Seed `p2p.db` or start the API once.")
        return

    base_line_items = [
        {
            "sku": "SKU-1002",
            "description": "Drywall Sheet",
            "qty_ordered": 3,
            "unit_cost": 10.0,
        }
    ]

    st.markdown("### Validation -> expect 422")
    _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="Create PO with empty line_items",
        method="POST",
        path="/purchase-orders",
        payload={"vendor_id": vendor_id, "line_items": []},
        expected_statuses={422},
    )

    st.markdown("### Submit conflict -> expect 409")
    create_po = _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="Create PO (DRAFT)",
        method="POST",
        path="/purchase-orders",
        payload={"vendor_id": vendor_id, "line_items": base_line_items},
        expected_statuses={200},
    )
    if not isinstance(create_po.response_json, dict):
        return
    po_id = str(create_po.response_json["id"])
    _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="Submit PO (first submit)",
        method="POST",
        path=f"/purchase-orders/{po_id}/submit",
        payload=None,
        expected_statuses={200},
    )
    _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="Submit PO (second submit -> conflict)",
        method="POST",
        path=f"/purchase-orders/{po_id}/submit",
        payload=None,
        expected_statuses={409},
    )

    st.markdown("### Invoice conflict -> expect 409")
    create_po_for_invoice = _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="Create PO (for invoice)",
        method="POST",
        path="/purchase-orders",
        payload={"vendor_id": vendor_id, "line_items": base_line_items},
        expected_statuses={200},
    )
    if not isinstance(create_po_for_invoice.response_json, dict):
        return
    po_id_for_invoice = str(create_po_for_invoice.response_json["id"])
    invoice_payload = {
        "vendor_id": vendor_id,
        "po_id": po_id_for_invoice,
        "invoice_number": f"INV-SCENARIO-{uuid.uuid4()}",
        "amount": 12.0,
    }
    create_invoice = _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="Create invoice (PENDING)",
        method="POST",
        path="/invoices",
        payload=invoice_payload,
        expected_statuses={200},
    )
    if not isinstance(create_invoice.response_json, dict):
        return
    invoice_id = str(create_invoice.response_json["id"])
    _run_step(
        base_url=base_url,
        client_id=client_id,
        timeout=timeout,
        label="Approve invoice (without match -> conflict)",
        method="POST",
        path=f"/invoices/{invoice_id}/approve",
        payload=None,
        expected_statuses={409},
    )

with st.sidebar:
    st.header("Connection")
    base_url = st.text_input("Base URL", value="http://localhost:8000")
    client_id = st.text_input("Client ID (X-Client-ID)", value="streamlit-debugger")
    timeout = st.number_input(
        "Timeout (seconds)",
        min_value=1.0,
        max_value=60.0,
        value=15.0,
        step=1.0,
    )
    if st.button("Ping /health", use_container_width=True):
        st.session_state["sidebar_health_result"] = _execute_call(
            source="sidebar: Ping /health",
            base_url=base_url,
            path="/health",
            method="GET",
            client_id=client_id,
            timeout=timeout,
            store_as_last=False,
        )
    if "sidebar_health_result" in st.session_state:
        sidebar_result: ApiCallResult = st.session_state["sidebar_health_result"]
        sidebar_status = sidebar_result.status_code
        if sidebar_status == 200:
            st.success("Health ping OK (HTTP 200)")
        elif sidebar_status is None:
            st.error(f"Health ping failed: {sidebar_result.error}")
        else:
            st.warning(f"Health ping returned HTTP {sidebar_status}")

tabs = st.tabs(
    [
        "Health",
        "Vendors",
        "Purchase Orders",
        "Invoices",
        "Use Case Scenarios",
        "Last Result",
    ]
)

with tabs[0]:
    st.markdown("### GET /health")
    if st.button("Call /health", key="health_btn"):
        _execute_call(
            source="Health tab: GET /health",
            base_url=base_url,
            path="/health",
            method="GET",
            client_id=client_id,
            timeout=timeout,
        )
    _render_latest_result_inline()

with tabs[1]:
    st.markdown("### Vendors")
    col1, col2 = st.columns(2)
    with col1:
        st.markdown("**GET /vendors**")
        if st.button("List vendors", key="vendors_list"):
            _execute_call(
                source="Vendors tab: GET /vendors",
                base_url=base_url,
                path="/vendors",
                method="GET",
                client_id=client_id,
                timeout=timeout,
            )
    with col2:
        st.markdown("**GET /vendors/{id}**")
        vendor_id = st.text_input("Vendor ID", key="vendor_id_get")
        if st.button("Get vendor", key="vendor_get"):
            _execute_call(
                source="Vendors tab: GET /vendors/{id}",
                base_url=base_url,
                path=f"/vendors/{vendor_id}",
                method="GET",
                client_id=client_id,
                timeout=timeout,
            )
    _render_latest_result_inline()

with tabs[2]:
    st.markdown("### Purchase Orders")
    left, right = st.columns(2)
    with left:
        st.markdown("**POST /purchase-orders**")
        po_payload = parse_json_input(
            "Purchase order payload",
            {
                "vendor_id": "VENDOR_ID_HERE",
                "line_items": [
                    {"sku": "SKU-100", "description": "Paper", "qty_ordered": 10, "unit_cost": 2.5}
                ],
            },
            "po_create_payload",
        )
        if st.button("Create purchase order", key="po_create") and po_payload is not None:
            _execute_call(
                source="PO tab: POST /purchase-orders",
                base_url=base_url,
                path="/purchase-orders",
                method="POST",
                payload=po_payload,
                client_id=client_id,
                timeout=timeout,
            )

        st.markdown("**GET /purchase-orders/{id}**")
        po_id_get = st.text_input("Purchase Order ID", key="po_id_get")
        if st.button("Get purchase order", key="po_get"):
            _execute_call(
                source="PO tab: GET /purchase-orders/{id}",
                base_url=base_url,
                path=f"/purchase-orders/{po_id_get}",
                method="GET",
                client_id=client_id,
                timeout=timeout,
            )
    with right:
        st.markdown("**POST /purchase-orders/{id}/submit**")
        po_id_submit = st.text_input("PO ID to submit", key="po_id_submit")
        if st.button("Submit purchase order", key="po_submit"):
            _execute_call(
                source="PO tab: POST /purchase-orders/{id}/submit",
                base_url=base_url,
                path=f"/purchase-orders/{po_id_submit}/submit",
                method="POST",
                client_id=client_id,
                timeout=timeout,
            )

        st.markdown("**POST /purchase-orders/{id}/receive**")
        po_id_receive = st.text_input("PO ID to receive", key="po_id_receive")
        receive_payload = parse_json_input(
            "Goods receipt payload",
            {
                "received_by": "warehouse-user",
                "line_items": [{"line_item_id": "LINE_ITEM_ID_HERE", "qty_received": 2}],
            },
            "po_receive_payload",
        )
        if st.button("Receive goods", key="po_receive") and receive_payload is not None:
            _execute_call(
                source="PO tab: POST /purchase-orders/{id}/receive",
                base_url=base_url,
                path=f"/purchase-orders/{po_id_receive}/receive",
                method="POST",
                payload=receive_payload,
                client_id=client_id,
                timeout=timeout,
            )
    _render_latest_result_inline()

with tabs[3]:
    st.markdown("### Invoices")
    left, right = st.columns(2)
    with left:
        st.markdown("**POST /invoices**")
        invoice_payload = parse_json_input(
            "Create invoice payload",
            {
                "vendor_id": "VENDOR_ID_HERE",
                "po_id": "PO_ID_HERE",
                "invoice_number": "INV-1001",
                "amount": 25.0,
            },
            "invoice_create_payload",
        )
        if st.button("Create invoice", key="invoice_create") and invoice_payload is not None:
            _execute_call(
                source="Invoice tab: POST /invoices",
                base_url=base_url,
                path="/invoices",
                method="POST",
                payload=invoice_payload,
                client_id=client_id,
                timeout=timeout,
            )
    with right:
        st.markdown("**POST /invoices/{id}/match**")
        invoice_id_match = st.text_input("Invoice ID to match", key="invoice_id_match")
        if st.button("Match invoice", key="invoice_match"):
            _execute_call(
                source="Invoice tab: POST /invoices/{id}/match",
                base_url=base_url,
                path=f"/invoices/{invoice_id_match}/match",
                method="POST",
                client_id=client_id,
                timeout=timeout,
            )

        st.markdown("**POST /invoices/{id}/approve**")
        invoice_id_approve = st.text_input("Invoice ID to approve", key="invoice_id_approve")
        if st.button("Approve invoice", key="invoice_approve"):
            _execute_call(
                source="Invoice tab: POST /invoices/{id}/approve",
                base_url=base_url,
                path=f"/invoices/{invoice_id_approve}/approve",
                method="POST",
                client_id=client_id,
                timeout=timeout,
            )
    _render_latest_result_inline()

with tabs[4]:
    st.markdown("### One-click scenarios")
    st.caption("Runs good/bad paths and prints expected vs actual HTTP status.")

    colA, colB = st.columns(2)
    with colA:
        if st.button("Run Happy Path (full PO->Invoice flow)", key="scenario_happy_path"):
            _run_happy_path_scenario(base_url=base_url, client_id=client_id, timeout=timeout)
    with colB:
        if st.button("Run Vendor Guardrails", key="scenario_vendor_bad_paths"):
            _run_vendor_bad_paths(base_url=base_url, client_id=client_id, timeout=timeout)

    st.divider()
    if st.button("Run Validation & Conflicts", key="scenario_validation_conflicts"):
        _run_validation_and_conflict_paths(base_url=base_url, client_id=client_id, timeout=timeout)
    _render_latest_result_inline()

with tabs[5]:
    st.markdown("### Latest call")
    if "last_result" in st.session_state:
        render_result(st.session_state["last_result"])
    else:
        st.info("No calls yet. Use any endpoint action to capture a result.")
