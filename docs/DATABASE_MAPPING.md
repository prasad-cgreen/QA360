# Database relationship mapping

## What is verified today
Source: the DBeaver navigator and data grid (2026-11-24). Nothing else is assumed.

**Tables present** in `cgreeninternalworkdb` (partial list visible): `app_settings`, `assignment_logs`, `bucket`,
`cache`, `cache_locks`, `cdr_checkpoints`, `cdr_outcomes` (~23 GB), `channels`, `cities`, `collection_outcome`,
`collections_messages` (~7.7 MB), `customer_addresses` (~618 MB), `customer_contacts` (~546 MB), `customer_details`,
`customer_profiles` (~514 MB), `dispositions`, `districts`, `dossier` (~7 GB), `dossier_prioritization_results`, …

**`dossier` columns seen**: `id` (PK, numeric), `dossier_code` (e.g. `54S6H2`, repeated across many rows, which
looks like an allocation or batch code), `dossier_file` (ETL file path such as `etl/processes/<ts>_<id>_HomeCredit…`),
`tenant_id`, `lender_id`, `product_id`, …

Observations that shaped the design:
- Many `dossier` rows share one `dossier_code` and `dossier_file`. Each ETL load inserts rows, so **one loan
  probably appears in several allocation rows**. The app de-duplicates by loan account number and keeps all row
  ids so history isn't lost.
- `cache` / `cache_locks` suggest a Laravel application schema. Laravel often has **no declared foreign keys**,
  so relationships will likely be *inferred* (`*_id` naming) and must be confirmed with the data owners.
- The table sizes mean every search and join column **must** be index-leading.

## Mapping file format (`backend/config/schema_mapping.yaml`)

```yaml
status: unverified | verified
lookup:                       # the table searches resolve to; here, dossier
  table: dossier
  primary_key: id
  phone:                      # one or more places a phone number can match
    - column: <dossier col>                       # direct
    - table: <contacts table>                     # or via a related table
      column: <phone col>
      link: { column: <contacts col>, lookup_column: <dossier col> }
  loan_account:
    - column: <dossier col>
customer:
  key: <dossier col>          # identifies one customer → groups their loans
  fields: { name: <dossier col>, mobile: <dossier col> }
  sources:                    # 1:1 enrichment, latest row wins
    - table: <profile table>
      link: { column: <profile col>, lookup_column: <dossier col> }
      order_by: { column: <updated col>, dir: desc }
      fields: { email: <col>, status: <col>, address: <col> }
loan:
  dedupe_by: loan_account_number
  fields: { loan_account_number: <col>, outstanding_balance: <col>, dpd: <col>, allocation_code: dossier_code }
  sources: []
sections:                     # one-to-many tabs
  - key: communications
    kind: communications      # payments | collections | communications | contacts | addresses
    table: <table>
    link: { column: <table col>, lookup_column: <dossier col> }
    order_by: { column: <ts col>, dir: desc }
    fields: { sent_at: <col>, channel: <col>, delivery_status: <col> }
    sortable: [sent_at]
    filterable: [channel, delivery_status]
freshness: { table: dossier, column: <indexed timestamp col> }
```

Logical field names are fixed in `backend/app/services/catalog.py`:

| Group | Logical fields |
|---|---|
| customer | `customer_id, name, mobile, alternate_mobile, email, address, city, state, pincode, status` |
| loan | `loan_account_number, loan_type, product, lender, sanctioned_amount, disbursal_date, tenure_months, outstanding_balance, emi_amount, overdue_amount, dpd, bucket, loan_status, allocation_code, allocated_on` |
| payments | `payment_date, amount, reference, method, status, remarks` |
| collections | `event_date, agent, disposition, collection_status, ptp_date, ptp_amount, next_followup, remarks` |
| communications | `sent_at, channel, direction, recipient, message, delivery_status, response` |
| contacts | `contact_type, value, is_primary, source, updated_at` |
| addresses | `address_type, address, city, state, pincode, updated_at` |

Unmapped fields show as "—". Unmapped sections show "Not available in the current data source".
A field can override catalog metadata: `email: { column: mail_id, pii: email, label: "Email ID" }`.

## Candidate relationships to verify (hypotheses, NOT facts)

Use the discovery report to confirm or reject each one. **Do not** copy these into the mapping until verified.

| Section | Likely source table(s) | Link to confirm |
|---|---|---|
| Customer profile | `customer_profiles`, `customer_details` | a customer id or dossier id column |
| Contacts / phone search | `customer_contacts` | customer or dossier id. Also check whether phones live here rather than on `dossier`. |
| Addresses | `customer_addresses` | same as above |
| Communications | `collections_messages` | dossier id? |
| Collections / dispositions | `collection_outcome`, `cdr_outcomes`, `dispositions`, `assignment_logs` | dossier id, plus a disposition code → `dispositions` |
| Payments | not visible in the partial table list | check the full list (e.g. `payments`, `receipts`, `transactions`) |
| Prioritization | `dossier_prioritization_results` | dossier id (possible extra loan fields) |

## Known data-quality risks to profile
- Phone formats (`+91`, `0` prefix, spaces, 12-digit with `91`). The search already matches six variants. The
  discovery profile shows which shapes actually occur. If an unexpected shape dominates (for example numbers stored with
  spaces in the middle), extend `phone_variants()` instead of using `LIKE`.
- Null or empty phone and loan columns, which the `null_or_empty_pct` profile reveals.
- Duplicate loans across allocations (`duplicate_ratio`), handled by dedupe.
- Character set or collation differences between joined columns, which can prevent index use. Check with `EXPLAIN`.
