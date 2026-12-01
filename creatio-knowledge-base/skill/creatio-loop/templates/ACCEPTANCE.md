# 012 Acceptance criteria

The table `plan.md` holds in the short form, moved here for a task that has the business files. Frozen by hash when the human
approves the plan (`evidence.py freeze <task folder>`); the dev never edits it.

| AC | Action | Expected result | Tier |
|---|---|---|---|
| AC-01 | push the package | `UsrShipment.UsrLabel` exists as Text 250 | probe |
| AC-02 | `ShipmentLabel.Build("Parcel", 7)` | `PARCEL-0007` | unit |
| AC-07 | performance | `UsrShipmentLabel_Process` for one shipment within 500 ms on the test site | process case with within |
