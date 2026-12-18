"""MCP tool definitions for the read-only Scaleway Billing server."""

from __future__ import annotations

TOOLS = [
    {
        "name": "list_invoices",
        "description": (
            "List Scaleway invoices, newest first. Optional filters: "
            "started_after / started_before (RFC 3339 or YYYY-MM-DD, "
            "inclusive bounds on the invoice start date, applied locally), "
            "paging via limit / offset."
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
        "name": "list_consumption",
        "description": (
            "Day-current Scaleway consumption per product for a billing "
            "period (what the current month has cost so far). Optional "
            "billing_period (YYYY-MM, default: current month); paging via "
            "limit / offset."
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
