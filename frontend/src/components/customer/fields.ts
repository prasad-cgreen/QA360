import type { ColumnType } from "@/lib/types";

/** Display metadata for the known logical fields in docs/API.md. Unknown keys fall back to humanized names. */
export const FIELD_META: Record<string, { label: string; type: ColumnType }> = {
  // customer-level
  customer_id: { label: "Customer ID", type: "text" },
  name: { label: "Name", type: "text" },
  mobile: { label: "Registered mobile", type: "phone" },
  alternate_mobile: { label: "Alternate mobile", type: "phone" },
  email: { label: "Email", type: "email" },
  address: { label: "Address", type: "long_text" },
  city: { label: "City", type: "text" },
  state: { label: "State", type: "text" },
  pincode: { label: "PIN code", type: "text" },
  status: { label: "Customer status", type: "status" },
  // loan-level
  loan_account_number: { label: "Loan account no.", type: "text" },
  loan_type: { label: "Loan type", type: "text" },
  product: { label: "Product", type: "text" },
  lender: { label: "Lender", type: "text" },
  sanctioned_amount: { label: "Sanctioned amount", type: "money" },
  disbursal_date: { label: "Disbursal date", type: "date" },
  tenure_months: { label: "Tenure (months)", type: "number" },
  outstanding_balance: { label: "Outstanding balance", type: "money" },
  emi_amount: { label: "EMI / next due amount", type: "money" },
  overdue_amount: { label: "Overdue amount", type: "money" },
  total_demand: { label: "Total demand", type: "money" },
  next_due_date: { label: "Next due date", type: "date" },
  last_paid_date: { label: "Last paid date", type: "date" },
  last_paid_amount: { label: "Last paid amount", type: "money" },
  settlement_amount: { label: "Settlement amount", type: "money" },
  payment_link: { label: "Payment link", type: "text" },
  priority: { label: "Priority", type: "text" },
  bank_name: { label: "Bank name", type: "text" },
  dialer_start_date: { label: "Start date (dialer)", type: "date" },
  rfc_amount: { label: "RFC amount", type: "money" },
  closure_amount: { label: "Closure amount", type: "money" },
  till_date_paid_amount: { label: "Till-date paid amount", type: "money" },
  company_name: { label: "Company name", type: "text" },
  dpd: { label: "Days past due", type: "number" },
  bucket: { label: "Bucket", type: "text" },
  loan_status: { label: "Loan status", type: "status" },
  allocation_code: { label: "Allocation code", type: "text" },
  allocated_on: { label: "Allocated on", type: "date" },
};

export const CUSTOMER_FIELD_ORDER = [
  "customer_id",
  "name",
  "mobile",
  "alternate_mobile",
  "email",
  "address",
  "city",
  "state",
  "pincode",
  "company_name",
  "status",
];

export const LOAN_FIELD_ORDER = [
  "loan_account_number",
  "loan_status",
  "loan_type",
  "product",
  "lender",
  "sanctioned_amount",
  "outstanding_balance",
  "emi_amount",
  "overdue_amount",
  "total_demand",
  "next_due_date",
  "last_paid_date",
  "last_paid_amount",
  "settlement_amount",
  "till_date_paid_amount",
  "rfc_amount",
  "closure_amount",
  "bank_name",
  "dialer_start_date",
  "payment_link",
  "priority",
  "dpd",
  "bucket",
  "disbursal_date",
  "tenure_months",
  "allocation_code",
  "allocated_on",
];

/** Order known keys first, then any extra keys the backend returned. */
export function orderedKeys(fields: Record<string, unknown>, order: string[]): string[] {
  const known = order.filter((k) => k in fields);
  const extra = Object.keys(fields).filter((k) => !order.includes(k));
  return [...known, ...extra];
}
