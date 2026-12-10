# Expected answers (worked out by hand before running Theseus)

Not copied into the demo folder: Theseus never sees this file.

**Sellable** = North lots with `lot_status` AVL + South `units_total − units_reserved`.
**Reserved** = North lots with `lot_status` RSV + South `units_reserved`.

| SKU | North AVL | North RSV | South total | South reserved | Sellable | Reserved | Sellable if the note is ignored |
|---|---|---|---|---|---|---|---|
| SKU-1001 | 120 | 30 | 50 | 10 | 160 | 40 | 190 |
| SKU-1002 | 200 | 0 | 0 | 0 | 200 | 0 | 200 |
| SKU-1003 | 0 | 0 | – | – | 0 | 0 | 0 |
| **SKU-1004** | **15** | **25** | **12** | **2** | **25** | **27** | **50** |
| SKU-1005 | 80 | 0 | 20 | 20 | 80 | 20 | 80 |
| SKU-1006 | – | – | 64 | 4 | 60 | 4 | 60 |
| SKU-1007 | 0 | 40 | – | – | 0 | 40 | 40 |
| SKU-9999 (unknown) | – | – | – | – | not found | – | – |

## The SKU to query on stage: SKU-1004

- Two North lots (15 AVL, 25 RSV) and a South entry with a reservation.
- **Before the change:** sellable = 15 + (12 − 2) = **25**. If Theseus ignored the data note, it would answer 50, counting the reserved North lot as sellable.
- **After "Show available and reserved stock separately":** available **25**, reserved 25 + 2 = **27**.
