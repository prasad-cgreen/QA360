"""Logical field catalog: what the dashboard knows how to display.

Physical tables/columns are NOT defined here. They come from config/schema_mapping.yaml, which
must reference verified columns only. This catalog gives each logical field a label, a display
type and a PII class (for masking).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FieldDef:
    label: str
    type: str = "text"  # text|date|datetime|money|number|status|phone|email|long_text|boolean
    pii: str | None = None  # phone|email|address|id|name


CUSTOMER_FIELDS: dict[str, FieldDef] = {
    "customer_id": FieldDef("Customer ID"),
    "name": FieldDef("Customer Name", pii="name"),
    "mobile": FieldDef("Registered Mobile", "phone", pii="phone"),
    "alternate_mobile": FieldDef("Alternate Mobile", "phone", pii="phone"),
    "email": FieldDef("Email", "email", pii="email"),
    "address": FieldDef("Address", "long_text", pii="address"),
    "city": FieldDef("City"),
    "state": FieldDef("State"),
    "pincode": FieldDef("PIN Code"),
    "status": FieldDef("Customer Status", "status"),
    "company_name": FieldDef("Company Name"),
}

LOAN_FIELDS: dict[str, FieldDef] = {
    "loan_account_number": FieldDef("Loan Account No."),
    "loan_type": FieldDef("Loan Type"),
    "product": FieldDef("Product"),
    "lender": FieldDef("Lender"),
    "sanctioned_amount": FieldDef("Sanctioned Amount", "money"),
    "disbursal_date": FieldDef("Disbursal Date", "date"),
    "tenure_months": FieldDef("Tenure (months)", "number"),
    "outstanding_balance": FieldDef("Outstanding Balance", "money"),
    "emi_amount": FieldDef("EMI Amount", "money"),
    "overdue_amount": FieldDef("Overdue Amount", "money"),
    "total_demand": FieldDef("Total Demand", "money"),
    "next_due_date": FieldDef("Next Due Date", "date"),
    "last_paid_date": FieldDef("Last Paid Date", "date"),
    "last_paid_amount": FieldDef("Last Paid Amount", "money"),
    "settlement_amount": FieldDef("Settlement Amount", "money"),
    "payment_link": FieldDef("Payment Link"),
    "priority": FieldDef("Priority"),
    # account attributes uploaded to the dialer (cdr_outcomes, latest non-empty value per loan)
    "bank_name": FieldDef("Bank Name"),
    "dialer_start_date": FieldDef("Start Date (dialer)", "date"),
    "rfc_amount": FieldDef("RFC Amount", "money"),
    "closure_amount": FieldDef("Closure Amount", "money"),
    "till_date_paid_amount": FieldDef("Till-date Paid Amount", "money"),
    "dpd": FieldDef("Days Past Due", "number"),
    "bucket": FieldDef("Bucket"),
    "loan_status": FieldDef("Loan Status", "status"),
    "allocation_code": FieldDef("Allocation Code"),
    "allocated_on": FieldDef("Allocated On", "date"),
}


@dataclass(frozen=True)
class SectionKind:
    title: str
    scope: str  # loan | customer
    fields: dict[str, FieldDef]


SECTION_KINDS: dict[str, SectionKind] = {
    "payments": SectionKind(
        "Payments & Transactions",
        "loan",
        {
            "payment_date": FieldDef("Payment Date", "datetime"),
            "amount": FieldDef("Amount", "money"),
            "reference": FieldDef("Transaction Ref."),
            "method": FieldDef("Method"),
            "status": FieldDef("Status", "status"),
            "remarks": FieldDef("Remarks", "long_text"),
        },
    ),
    "collections": SectionKind(
        "Collections & Recovery",
        "loan",
        {
            "event_date": FieldDef("Date", "datetime"),
            "agent": FieldDef("Agent"),
            "disposition": FieldDef("Disposition", "status"),
            "collection_status": FieldDef("Collection Status", "status"),
            "ptp_date": FieldDef("PTP Date", "date"),
            "ptp_amount": FieldDef("PTP Amount", "money"),
            "next_followup": FieldDef("Next Follow-up", "datetime"),
            "remarks": FieldDef("Remarks", "long_text"),
        },
    ),
    "communications": SectionKind(
        "Communication History",
        "loan",
        {
            "sent_at": FieldDef("Timestamp", "datetime"),
            "channel": FieldDef("Channel", "status"),
            "direction": FieldDef("Direction"),
            "recipient": FieldDef("Recipient", "phone", pii="phone"),
            "message": FieldDef("Message / Template", "long_text"),
            "delivery_status": FieldDef("Delivery Status", "status"),
            "response": FieldDef("Customer Response", "long_text"),
        },
    ),
    "contacts": SectionKind(
        "Contact Numbers",
        "customer",
        {
            "contact_type": FieldDef("Type"),
            "value": FieldDef("Contact", "phone", pii="phone"),
            "is_primary": FieldDef("Primary", "boolean"),
            "source": FieldDef("Source"),
            "updated_at": FieldDef("Updated", "datetime"),
        },
    ),
    "addresses": SectionKind(
        "Addresses",
        "customer",
        {
            "address_type": FieldDef("Type"),
            "address": FieldDef("Address", "long_text", pii="address"),
            "city": FieldDef("City"),
            "state": FieldDef("State"),
            "pincode": FieldDef("PIN Code"),
            "updated_at": FieldDef("Updated", "datetime"),
        },
    ),
}

# Default section order shown when a data source does not define the section at all.
DEFAULT_SECTIONS = ["payments", "collections", "communications", "contacts", "addresses"]
