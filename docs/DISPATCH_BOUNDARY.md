# Case study: A database permit is not an external send

One worker reserves a synthetic order intent; another books a loss in the same
SQLite database. Which decisions can the database actually enforce?

```bash
python3 examples/dispatch_boundary.py
```

The script uses only the Python standard library, two SQLite connections, a
temporary database for each case, and an in-memory fake adapter. It does not
load configuration, credentials, or market data. It cannot submit an order.

| Synthetic event order | Local decision | Fake adapter calls |
| --- | --- | ---: |
| The peer commits a loss before the permit | Held at the loss limit | 0 |
| The peer commits a loss after the permit, before invocation | Permit no longer reflects current risk | 1 |
| The peer commits a loss while the fake call is in progress | The peer can still write | 1 |

All three cases attempt to claim the same signal again on the second
connection. The original ID is returned and a replacement is not created.
The test asserts the middle case as a **counterexample**, not as desirable
behavior.

## Design trade-off

A short database transaction can serialize a claim and check the risk ledger
at the point it grants permission. It cannot make a later external call part
of that decision. Another read moves the boundary without eliminating it.
Holding a writer lock across a request would also make unrelated risk updates
wait for network latency. This example intentionally keeps that lock local to
bookkeeping.

The model does not prove exactly-once execution, exchange order status, or
protective-order behavior. It isolates a specific safety requirement: if a
real system must prevent a send after a peer has committed a disqualifying
loss, its external dispatch boundary must support that ordering. This
portfolio edition contains no such live integration.
