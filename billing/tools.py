"""MCP tool definitions for the read-only Scaleway Billing server."""

from __future__ import annotations

TOOLS = [
    {
        "name": "list_invoices",
        "description": (
            "List Scaleway invoices, newest first. Optional filters: "
            "started_after / started_before (RFC 3339 or YYYY-MM-DD, "
            "inclusive bounds on the invoice start date, applied locally) "
            "and invoice_type (periodic/purchase/credit_note, applied "
            "server-side), paging via limit / offset. Without date filters "
            "the fetch stops at the paging window and total is the API's "
            "overall count; with date filters total is the filtered count."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max invoices to return (default 20, max 100).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of invoices to skip (default 0).",
                },
                "started_after": {
                    "type": "string",
                    "description": "Only invoices starting on or after this date (YYYY-MM-DD or RFC 3339).",
                },
                "started_before": {
                    "type": "string",
                    "description": "Only invoices starting on or before this date (YYYY-MM-DD or RFC 3339).",
                },
                "invoice_type": {
                    "type": "string",
                    "enum": ["periodic", "purchase", "credit_note"],
                    "description": (
                        "Filter by invoice type - applied server-side by "
                        "the API. The official path for credit notes (the "
                        "CSV export endpoint rejects "
                        "invoice_type=credit_note, issue #81)."
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_invoice",
        "description": (
            "Get a single Scaleway invoice by its ID, including line-item "
            "details and the download URL."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "invoice_id": {
                    "type": "string",
                    "description": "Invoice UUID (from list_invoices).",
                }
            },
            "required": ["invoice_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_invoice_pdf",
        "description": (
            "Download an issued invoice as PDF, Base64-encoded "
            "({invoice_id, mime_type, size_bytes, data_base64}) - decode "
            "data_base64 locally and deliver it as a file. Voided or "
            "not-yet-issued invoices have no PDF and return a readable "
            "error. The payload is capped (BILLING_MAX_PDF_BYTES, default "
            "4 MiB) - for larger PDFs use the download_url from get_invoice."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "invoice_id": {
                    "type": "string",
                    "description": "Invoice UUID (from list_invoices).",
                },
            },
            "required": ["invoice_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "export_invoices",
        "description": (
            "Export invoices as CSV (the Billing API's standard export) - "
            "inline as {mime_type, size_bytes, data_text}; save data_text "
            "as a .csv file for the user. All filters optional, applied "
            "server-side: billing_period_start_after/before (YYYY-MM-DD, "
            "sent as midnight UTC; boundary semantics per the API) and "
            "invoice_type (periodic, purchase, credit_note). Payload "
            "capped at 4 MiB (BILLING_MAX_CSV_BYTES) - narrow the export "
            "via the filters if exceeded."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "billing_period_start_after": {
                    "type": "string",
                    "description": "Only invoices starting after this date (YYYY-MM-DD).",
                },
                "billing_period_start_before": {
                    "type": "string",
                    "description": "Only invoices starting before this date (YYYY-MM-DD).",
                },
                "invoice_type": {
                    "type": "string",
                    "enum": ["periodic", "purchase", "credit_note"],
                    "description": "Filter by invoice type.",
                },
            },
            "required": [],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_invoice_lines",
        "description": (
            "All line items of a given invoice (per-product/per-resource "
            "breakdown for chargeback and reconciliation). The invoice "
            "header (get_invoice) does not embed lines - this is the "
            "dedicated source. Paging via limit / offset; standard list "
            "envelope {total, truncated, results}."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "invoice_id": {
                    "type": "string",
                    "description": "Invoice UUID (from list_invoices).",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max line rows to return (default 20, max 100).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of rows to skip (default 0).",
                },
            },
            "required": ["invoice_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_discount_lines",
        "description": (
            "Discount lines of a given invoice - where credits were "
            "applied on that specific invoice (unlike list_discounts, "
            "which lists current voucher/free-tier balances across the "
            "organization). Paging via limit / offset; standard list "
            "envelope {total, truncated, results}."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "invoice_id": {
                    "type": "string",
                    "description": "Invoice UUID (from list_invoices).",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max discount rows to return (default 20, max 100).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of rows to skip (default 0).",
                },
            },
            "required": ["invoice_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_consumption",
        "description": (
            "Day-current Scaleway consumption per product for a billing "
            "period (what the current month has cost so far). Optional "
            "billing_period (YYYY-MM, default: current month); paging via "
            "limit / offset. Rate limits: sequential calls, small "
            "batches - fail fast on the first 429."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "billing_period": {
                    "type": "string",
                    "description": "Billing period YYYY-MM (default: current month).",
                    "pattern": "^\\d{4}-(0[1-9]|1[0-2])$",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max consumption rows to return (default 20, max 100).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of rows to skip (default 0).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_discounts",
        "description": (
            "List Scaleway discounts (free-tier credit / voucher balances) "
            "with mode, value_used and value_remaining. Discounts are not "
            "period-scoped; paging via limit / offset."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max discount rows to return (default 20, max 100).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of rows to skip (default 0).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_charges",
        "description": (
            "Raw per-resource consumption charges (FinOps API) - which single "
            "resource drives a product line, for any time window (not just "
            "billing periods). Optional inclusive window via start_date_after / "
            "end_date_before (RFC 3339 or YYYY-MM-DD); clamp_to_time_range=true "
            "slices charges exactly to the window (partial charges for usage "
            "overlapping the bounds), false returns only fully-contained "
            "charges. Filters: resource_ids, skus, invoice_ids. Note: FinOps "
            "data is calculated differently from consumption data - small "
            "discrepancies are expected; resource_name is only set if the "
            "product enabled the backend transfer. Paging via limit / offset."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "start_date_after": {
                    "type": "string",
                    "description": (
                        "Window start, inclusive (RFC 3339 or YYYY-MM-DD; "
                        "date-only means midnight UTC)."
                    ),
                },
                "end_date_before": {
                    "type": "string",
                    "description": (
                        "Window end, inclusive (RFC 3339 or YYYY-MM-DD; must "
                        "not be before start_date_after)."
                    ),
                },
                "resource_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only charges for these resource IDs.",
                },
                "skus": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only charges for these SKU IDs.",
                },
                "invoice_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only charges on these invoice IDs.",
                },
                "clamp_to_time_range": {
                    "type": "boolean",
                    "description": (
                        "true: charges overlapping the window are sliced to it "
                        "(partial values); false: only fully-contained charges."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max charge rows to return (default 20, max 100).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of rows to skip (default 0).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_budgets",
        "description": (
            "List Scaleway billing budgets: consumption_limit per month, "
            "enabled flag, scope - including their alerts (the API inlines "
            "them per budget). Read-only - creating or changing budgets "
            "happens in the Scaleway Console. For a flat alert view use "
            "list_budget_alerts. Paging via limit / offset."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max budget rows to return (default 20, max 100).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of rows to skip (default 0).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_budget_alerts",
        "description": (
            "Flat view of budget alerts (threshold + notifications per "
            "row, with budget_id/budget_name for the join), built "
            "client-side from the budgets list - the API has no separate "
            "list-endpoint for alerts. Optionally filtered to one budget "
            "via budget_id. Read-only. Paging via limit / offset."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "budget_id": {
                    "type": "string",
                    "description": "Only alerts of this budget (from list_budgets).",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max alert rows to return (default 20, max 100).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of rows to skip (default 0).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_catalog_prices",
        "description": (
            "Retail list prices per product/SKU from Scaleway's public "
            'Product Catalog - answers "what would X cost?" (gross prices, '
            "no free-tier credits or discounts; those live in the billing "
            "tools). Exactly ONE locality required: global_catalog, region, "
            "zone or datacenter. Optional filters: product_types, status "
            "(long forms or mapped short forms ga/beta/eol). Catalog SKUs "
            "and billing SKUs are not guaranteed to match 1:1 - join "
            "client-side on identifiers. API is alpha (v2alpha1); unknown "
            "response fields are passed through, never an error. Paging via "
            "limit / offset. Rate limits: call sequentially, small batches, "
            "fail fast on the first 429 - parallel bursts get rate-limited "
            "by the upstream API."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "global_catalog": {
                    "type": "boolean",
                    "description": "Use when a product is not tied to a locality (exactly one locality param).",
                },
                "region": {
                    "type": "string",
                    "description": "Region filter, e.g. fr-par (exactly one locality param).",
                },
                "zone": {
                    "type": "string",
                    "description": "Zone filter, e.g. fr-par-1 (exactly one locality param).",
                },
                "datacenter": {
                    "type": "string",
                    "description": "Datacenter filter (exactly one locality param).",
                },
                "product_types": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Product families to include. Observed valid values "
                        "(2026-12-21, alpha - may change): instance, "
                        "object_storage, serverless_functions, kubernetes, "
                        "load_balancer, block_storage, apple_silicon, "
                        "generative_apis. Zonal types (instance, "
                        "load_balancer, block_storage, apple_silicon) return "
                        "0 rows for a region/global locality - use a zone "
                        "or datacenter locality for them."
                    ),
                },
                "status": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Lifecycle status filter (one or more). Long forms "
                        "(SDK enum): public_beta, preview, "
                        "general_availability, end_of_new_features, "
                        "end_of_growth, end_of_deployment, end_of_support, "
                        "end_of_sale, end_of_life, retired. Short forms are "
                        "mapped server-side: ga -> general_availability, "
                        "beta -> public_beta, eol -> end_of_life."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max product rows to return (default 20, max 100).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of rows to skip (default 0).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_taxes",
        "description": (
            "List consumption taxes (applied rates and tax values) for a "
            "billing period. Optional billing_period (YYYY-MM, default: "
            "current month); paging via limit / offset."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "billing_period": {
                    "type": "string",
                    "description": "Billing period YYYY-MM (default: current month).",
                    "pattern": "^\\d{4}-(0[1-9]|1[0-2])$",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max tax rows to return (default 20, max 100).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Number of rows to skip (default 0).",
                },
            },
            "additionalProperties": False,
        },
    },
]
