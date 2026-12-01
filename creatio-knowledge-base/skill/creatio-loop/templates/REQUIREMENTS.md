# 012 Requirements

One line per requirement: `REQ-nn: <text> (<the AC ids that prove it>)`. `trace.py` reads this file as the top of the chain
(`REQ -> AC -> artifact -> case -> evidence`); a requirement with no criterion, or naming a criterion the table lacks, is an orphan.

- REQ-01: a new shipment gets its label on insert (AC-02, AC-03)
- REQ-02: the label follows the shipment number until the status is Shipped (AC-04)
- REQ-03: a Shipped shipment's label cannot be edited (AC-06)
