# Warehouse data notes

- **North** (`warehouse_north.csv`) records stock in lots, so a SKU can have several rows. A lot with
  `lot_status` **RSV** is reserved for confirmed customer orders: it is on the shelf but can't be sold.
  Only lots with `lot_status` **AVL** can be sold.
- **South** (`warehouse_south.json`) records one entry per SKU. `units_total` counts every unit in the
  building, including the `units_reserved`.
