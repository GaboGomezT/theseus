# orders.json: data dictionary

Exported nightly from the billing database. One JSON array; each element is one order.

| Field | Type | Meaning |
|---|---|---|
| `id` | int | Order number, unique. |
| `customer_id` | int | The customer who placed the order. |
| `status` | string | Where the order is in its life cycle (see below). |
| `total_cents` | int | Order total in cents (USD). |
| `created_at` | string | When the order was placed, ISO 8601 in UTC. |

## Status values

- `pending`: placed, not yet paid.
- `paid`: payment captured.
- `shipped`: handed to the carrier.
- `refunded`: payment returned to the customer.

Orders migrated from the old billing system (before 2020) still carry its one-letter codes.
The only one left in the data is `P`, the legacy code for `paid`: an order with status `P` is a paid order.
Reports and queries must treat `P` exactly like `paid`.
