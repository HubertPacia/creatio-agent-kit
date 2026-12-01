# 012 Actors

The roles that touch the task and what each may do. The source of the rights rows of the acceptance table.

| Actor | Role in Creatio | Allowed | Refused |
|---|---|---|---|
| Warehouse clerk | `UsrWarehouse` | read and edit a shipment that is not Shipped | edit a Shipped shipment |
| Supervisor | `Supervisor` | everything on `UsrShipment` | - |
