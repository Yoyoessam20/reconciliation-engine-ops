"""Rules version 2 (SYNTHETIC data): four approved changes on top of version 1.

1. An invoice with no lines is flagged and never matched to an order.
2. Returned goods reduce what was received, unless a credit note covers them.
3. Goods are reported as unbilled only after a grace period.
4. Instalments are added up before judging duplicates or wrong amounts.

reconcile.py stays as version 1. A credit note is an invoice whose line
quantities are all negative and whose po_reference names the order.
"""
from collections import Counter, defaultdict
from datetime import date

import reconcile as v1

GRACE_DAYS = 14                     # flagged only when a delivery is OLDER than this
COMPLEMENT_WINDOW_DAYS = 30         # an unreferenced second instalment must follow this soon


def days_between(earlier, later):
    return (date.fromisoformat(later) - date.fromisoformat(earlier)).days


class ReconcilerV2(v1.Reconciler):
    def __init__(self, connection, as_of=None, grace_days=GRACE_DAYS):
        super().__init__(connection)
        # Never today's date: the same input must give the same result later.
        self.as_of = str(as_of) if as_of else self.db.execute("""
            SELECT max(day) FROM (SELECT movement_date AS day FROM wh_movements
                UNION ALL SELECT invoice_date FROM ap_invoices
                UNION ALL SELECT payment_date FROM bank_payments)""").fetchone()[0]
        self.grace_days = grace_days
        self.unlinked_returns = []
        self.db.executescript("""
            CREATE TEMP TABLE empty_invoice AS SELECT invoice_id FROM ap_invoices
                WHERE invoice_id NOT IN (SELECT invoice_id FROM ap_invoice_lines);
            CREATE TEMP TABLE credit_note AS SELECT invoice_id FROM ap_invoice_lines
                GROUP BY invoice_id HAVING max(quantity) < 0;
            -- A temp view hides the real table from the version 1 queries.
            CREATE TEMP VIEW ap_invoices AS SELECT * FROM main.ap_invoices
                WHERE invoice_id NOT IN (SELECT invoice_id FROM empty_invoice)
                  AND invoice_id NOT IN (SELECT invoice_id FROM credit_note);
        """)

    # Returns ------------------------------------------------------------

    def match_movements(self):
        self.db.execute("""CREATE TEMP TABLE movement_match
                           (movement_id INTEGER, po_number TEXT, sku TEXT,
                            quantity INTEGER, rule TEXT)""")
        returned, unreferenced = self._match_referenced_returns()
        matched, received = set(), Counter()
        for rule, condition in v1.MOVEMENT_RULES:
            query = v1.MOVEMENT_PO.format(condition=condition)
            for movement_id, po, sku, quantity, ordered in self.db.execute(query).fetchall():
                # Replacements for returned goods may exceed the ordered quantity.
                if movement_id in matched or received[po, sku] + quantity > ordered + returned[po, sku]:
                    continue
                matched.add(movement_id)
                received[po, sku] += quantity
                self._movement(movement_id, po, sku, quantity, rule)
        self._match_unreferenced_returns(unreferenced)

    def _movement(self, movement_id, po, sku, quantity, rule):
        self.db.execute("INSERT INTO movement_match VALUES (?, ?, ?, ?, ?)",
                        (movement_id, po, sku, quantity, rule))

    def _match_referenced_returns(self):
        returned, unreferenced = Counter(), []
        rows = self.db.execute(f"""
            SELECT m.movement_id, m.branch_code, m.movement_date, m.sku, m.quantity, p.po_number
            FROM wh_movements m
            LEFT JOIN (SELECT p.po_number, p.branch_code, o.sku FROM proc_purchase_orders p
                       JOIN proc_po_lines o USING (po_number)) p
              ON p.sku = m.sku AND p.branch_code = m.branch_code
             AND (m.po_reference = p.po_number
                  OR {v1.po_key('m.po_reference')} = {v1.po_key('p.po_number')})
            WHERE m.movement_type = 'return' ORDER BY m.movement_id, p.po_number""").fetchall()
        for movement_id, branch, day, sku, quantity, po in rows:
            if po is None:
                unreferenced.append((movement_id, branch, day, sku, quantity))
            else:
                returned[po, sku] += quantity
                self._movement(movement_id, po, sku, -quantity, "return")
        return returned, unreferenced

    def _match_unreferenced_returns(self, unreferenced):
        """Link only when a single order could have supplied the goods."""
        for movement_id, branch, day, sku, quantity in unreferenced:
            candidates = self.db.execute("""
                SELECT r.po_number FROM movement_match r
                JOIN proc_purchase_orders p USING (po_number)
                LEFT JOIN wh_movements m ON m.movement_id = r.movement_id
                WHERE r.sku = ? AND p.branch_code = ?
                GROUP BY r.po_number
                HAVING sum(r.quantity) >= ? AND min(m.movement_date) <= ?""",
                (sku, branch, quantity, day)).fetchall()
            if len(candidates) == 1:
                self._movement(movement_id, candidates[0][0], sku, -quantity, "return")
            else:
                self.unlinked_returns.append(movement_id)

    # Credit notes and empty invoices ------------------------------------

    def _apply_credit_notes(self):
        rows = self.db.execute(f"""
            SELECT c.invoice_id, c.supplier_code, c.invoice_date, c.total_cents, p.po_number
            FROM main.ap_invoices c
            LEFT JOIN proc_purchase_orders p ON p.supplier_code = c.supplier_code
                 AND (c.po_reference = p.po_number
                      OR {v1.po_key('c.po_reference')} = {v1.po_key('p.po_number')})
                 AND NOT EXISTS (SELECT 1 FROM ap_invoice_lines l
                     WHERE l.invoice_id = c.invoice_id AND l.sku NOT IN
                           (SELECT sku FROM proc_po_lines WHERE po_number = p.po_number))
            WHERE c.invoice_id IN (SELECT invoice_id FROM credit_note)
            ORDER BY c.invoice_id""").fetchall()
        seen, self.credit_cents = {}, Counter()
        for invoice_id, supplier, day, total, po in rows:
            lines = self.db.execute(
                "SELECT sku, quantity, unit_price_cents FROM ap_invoice_lines "
                "WHERE invoice_id = ? ORDER BY sku", (invoice_id,)).fetchall()
            summed = sum(quantity * price for _, quantity, price in lines)
            if total != summed:
                self.flag("invoice_total_error", "ap_invoices", invoice_id,
                          f"printed {total}, lines add to {summed}")
            if po is None:
                self.flag("invoice_without_po", "ap_invoices", invoice_id,
                          "credit note matches no order")
                continue
            signature = (supplier, po, tuple(lines))
            if signature in seen and days_between(seen[signature][1], day) <= v1.DUPLICATE_WINDOW_DAYS:
                self.flag("duplicate_invoice", "ap_invoices", invoice_id,
                          "identical credit note", related=seen[signature][0])
                continue
            seen[signature] = (invoice_id, day)
            self.credit_cents[po] += total
            for sku, quantity, _ in lines:
                # Credited units no longer need to have been received.
                self._movement(None, po, sku, -quantity, "credit_note")

    def check_invoices(self):
        self._apply_credit_notes()
        super().check_invoices()
        for (invoice_id,) in self.db.execute(
                "SELECT invoice_id FROM empty_invoice ORDER BY invoice_id").fetchall():
            self.flag("invoice_without_po", "ap_invoices", invoice_id, "invoice has no lines")

    # Grace period -------------------------------------------------------

    def check_receipts(self):
        rows = self.db.execute("""
            SELECT r.po_number, max(m.movement_date)
            FROM movement_match r LEFT JOIN wh_movements m USING (movement_id)
            WHERE r.rule <> 'credit_note' AND NOT EXISTS (
                SELECT 1 FROM invoice_match x JOIN ap_invoice_lines l USING (invoice_id)
                WHERE x.po_number = r.po_number AND l.sku = r.sku)
            GROUP BY r.po_number, r.sku HAVING sum(r.quantity) > 0""").fetchall()
        newest = {}
        for po, day in rows:
            newest[po] = max(day, newest.get(po, day))
        for po, day in sorted(newest.items()):
            if days_between(day, self.as_of) > self.grace_days:
                self.flag("received_not_billed", "proc_purchase_orders", po,
                          "goods received, never invoiced")

    # Instalments --------------------------------------------------------

    def check_payments(self):
        consumed, settled = self._settle_instalments()
        self.db.execute("CREATE TEMP TABLE used_payment (payment_id INTEGER PRIMARY KEY)")
        self.db.execute("CREATE TEMP TABLE settled_invoice (invoice_id INTEGER PRIMARY KEY)")
        self.db.executemany("INSERT INTO used_payment VALUES (?)", [(p,) for p in sorted(consumed)])
        self.db.executemany("INSERT INTO settled_invoice VALUES (?)", [(i,) for i in sorted(settled)])
        self.db.executescript("""
            DROP VIEW temp.ap_invoices;
            CREATE TEMP VIEW ap_invoices AS SELECT * FROM main.ap_invoices
                WHERE invoice_id NOT IN (SELECT invoice_id FROM credit_note)
                  AND invoice_id NOT IN (SELECT invoice_id FROM settled_invoice);
            CREATE TEMP VIEW bank_payments AS SELECT * FROM main.bank_payments
                WHERE payment_id NOT IN (SELECT payment_id FROM used_payment);
        """)
        super().check_payments()

    def _settle_instalments(self):
        invoices, open_amounts = {}, defaultdict(list)
        for invoice_id, supplier, key, total, po, due in self.db.execute(f"""
                SELECT i.invoice_id, i.supplier_code, {v1.invoice_key('i.invoice_number')},
                       i.total_cents, m.po_number, i.due_date
                FROM main.ap_invoices i LEFT JOIN invoice_match m USING (invoice_id)
                WHERE i.invoice_id NOT IN (SELECT invoice_id FROM duplicates)
                  AND i.invoice_id NOT IN (SELECT invoice_id FROM credit_note)
                ORDER BY i.invoice_id""").fetchall():
            invoices.setdefault((supplier, key), (invoice_id, total, po))
            open_amounts[supplier].append((invoice_id, total, due))

        referenced, unreferenced = defaultdict(list), defaultdict(list)
        for payment_id, day, amount, supplier, key in self.db.execute(f"""
                SELECT b.payment_id, b.payment_date, b.amount_cents, s.supplier_code,
                       {v1.invoice_key('b.reference_text')}
                FROM bank_payments b JOIN suppliers s ON upper(b.payee_name) IN
                    (upper(s.supplier_name), upper(replace(s.supplier_name, ' Supplies', '')))
                ORDER BY b.payment_id""").fetchall():
            own = invoices.get((supplier, key))
            if own and not self._fits(amount, {own[1]}) and self._pays_another(
                    own[0], day, amount, open_amounts[supplier]):
                continue        # a full payment with a wrong reference, not an instalment
            if own:
                referenced[supplier, key].append((payment_id, day, amount))
            else:
                unreferenced[supplier].append((payment_id, day, amount))

        consumed, settled = set(), set()
        for (supplier, key), payments in referenced.items():
            invoice_id, total, po = invoices[supplier, key]
            net = total + self.credit_cents[po]
            targets = {total, net}
            # A payment of the full amount (or more) is left to the version 1 rules.
            full = [p for p in payments if p[2] >= total - v1.PAYMENT_TOLERANCE_CENTS]
            pays_net = net != total and any(self._fits(p[2], {net}) for p in payments)
            if full and not pays_net:
                continue
            paid, parts, extras, complete = 0, [], [], False
            for payment in payments:
                if complete:
                    extras.append(payment)
                    continue
                paid += payment[2]
                parts.append(payment)
                complete = self._fits(paid, targets)
            if not complete and len(parts) == 1:
                partner = self._complement(parts[0], unreferenced[supplier], targets, consumed)
                if partner:
                    parts.append(partner)
                    paid += partner[2]
                    complete = True
            if not complete and len(parts) == 1:
                continue        # one short payment: version 1 reports the mismatch
            settled.add(invoice_id)
            consumed.update(p[0] for p in parts + extras)
            if not complete:
                self.flag("payment_amount_mismatch", "bank_payments", parts[0][0],
                          f"paid {paid} in {len(parts)} payments, invoiced {net}",
                          related=invoice_id, matched_by="instalments")
            for extra in extras:
                self.flag("duplicate_payment", "bank_payments", extra[0],
                          "invoice already paid", related=parts[0][0])
        return consumed, settled

    def _pays_another(self, invoice_id, day, amount, candidates):
        return any(other != invoice_id and self._fits(amount, {total})
                   and abs(days_between(due, day)) <= v1.PAYMENT_WINDOW_DAYS
                   for other, total, due in candidates)

    @staticmethod
    def _fits(amount, targets):
        return any(abs(amount - t) <= v1.PAYMENT_TOLERANCE_CENTS for t in targets)

    def _complement(self, first, candidates, targets, consumed):
        """The one unreferenced payment that completes a referenced instalment."""
        found = [p for p in candidates
                 if p[0] not in consumed
                 and abs(days_between(first[1], p[1])) <= COMPLEMENT_WINDOW_DAYS
                 and self._fits(first[2] + p[2], targets)]
        return found[0] if len(found) == 1 else None
