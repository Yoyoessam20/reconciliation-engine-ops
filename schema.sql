-- Reconciliation Engine schema. ALL DATA LOADED HERE IS SYNTHETIC.
--
-- Four independent source systems (prefixes proc_, wh_, ap_, bank_).
-- There are deliberately no foreign keys between them: they link only through
-- codes and typed reference text, which can be mistyped or missing.
-- Foreign keys exist only between a header and its lines inside one system.
-- Money is stored as integer cents to avoid floating-point rounding errors.

-- Master data -------------------------------------------------------------

CREATE TABLE branches (
    branch_code TEXT PRIMARY KEY,
    branch_name TEXT NOT NULL
) STRICT;

CREATE TABLE suppliers (
    supplier_code      TEXT PRIMARY KEY,
    supplier_name      TEXT NOT NULL,
    payment_terms_days INTEGER NOT NULL
) STRICT;

CREATE TABLE products (
    sku          TEXT PRIMARY KEY,
    product_name TEXT NOT NULL
) STRICT;

-- Procurement: what was ordered ------------------------------------------

CREATE TABLE proc_purchase_orders (
    po_number     TEXT PRIMARY KEY,
    supplier_code TEXT NOT NULL,
    branch_code   TEXT NOT NULL,
    order_date    TEXT NOT NULL
) STRICT;

CREATE TABLE proc_po_lines (
    po_number        TEXT    NOT NULL REFERENCES proc_purchase_orders,
    line_number      INTEGER NOT NULL,
    sku              TEXT    NOT NULL,
    quantity         INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL,
    PRIMARY KEY (po_number, line_number)
) STRICT;

-- Warehouse: what physically moved ---------------------------------------

CREATE TABLE wh_movements (
    movement_id   INTEGER PRIMARY KEY,
    branch_code   TEXT    NOT NULL,
    movement_date TEXT    NOT NULL,
    movement_type TEXT    NOT NULL CHECK (movement_type IN ('receipt', 'return')),
    sku           TEXT    NOT NULL,
    quantity      INTEGER NOT NULL,
    po_reference  TEXT              -- typed by warehouse staff
) STRICT;

-- Accounts payable: what suppliers billed --------------------------------

CREATE TABLE ap_invoices (
    invoice_id     INTEGER PRIMARY KEY,
    invoice_number TEXT    NOT NULL,  -- not unique: duplicates must be storable
    supplier_code  TEXT    NOT NULL,
    branch_code    TEXT    NOT NULL,
    invoice_date   TEXT    NOT NULL,
    due_date       TEXT    NOT NULL,
    po_reference   TEXT,
    total_cents    INTEGER NOT NULL   -- as printed; may disagree with the lines
) STRICT;

CREATE TABLE ap_invoice_lines (
    invoice_id       INTEGER NOT NULL REFERENCES ap_invoices,
    line_number      INTEGER NOT NULL,
    sku              TEXT    NOT NULL,
    quantity         INTEGER NOT NULL,
    unit_price_cents INTEGER NOT NULL,
    PRIMARY KEY (invoice_id, line_number)
) STRICT;

-- Bank: what was paid -----------------------------------------------------

CREATE TABLE bank_payments (
    payment_id     INTEGER PRIMARY KEY,
    payment_date   TEXT    NOT NULL,
    payee_name     TEXT    NOT NULL,  -- banks record names, not supplier codes
    amount_cents   INTEGER NOT NULL,
    reference_text TEXT               -- usually mentions the invoice number
) STRICT;
