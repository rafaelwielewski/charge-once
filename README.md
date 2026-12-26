# charge-once

A payment router. When a provider goes down or gets slow, sales move to the next one, and come back when it recovers. **No customer is charged twice along the way.**

The hard part is not switching. It is knowing *when switching is safe*. A provider that did not answer may have charged the card anyway, or may be about to.

Designed by me, implemented with AI coding agents (Claude Code), and validated with an automated test suite.

## The same incident, three ways to switch

`make demo` sends 1,800 orders through a one-minute incident and pays each one with three strategies at the same time. Then it reads the providers' own ledgers and counts.

```text
  time   atlas  boreal  cobalt  pending   share of new sales atlas may take
   5s  >> atlas goes dark: half the charges get in, nothing answers
   5s     149       0       0       0   100%
   6s  >> kill -9 on api-1, with charges in flight
  10s       1      69       0      32   0%
  15s  >> atlas answers again, but slow: it charges after 4 s, callers wait 2 s
  15s       0     141       0      46   0%
  20s       3     157       0       1   0%
  25s  >> atlas is healthy again, api-1 restarts
  25s       0     150       0       0   10%
  30s      91      60       0       0   100%
  35s     150       0       0       0   100%
  40s     151       0       0       0   100%
  45s     150       0       0       0   100%
  50s     150       0       0       0   100%
  55s     150       0       0       0   100%
  60s     149       0       0       0   100%

1800 orders, each paid by three strategies through the same incident
                                     charged twice
switch on timeout                              449
look it up, switch if not found                300
charge-once                                      0

charge-once: 1759 approved, 41 failed
answered "processing" at first, settled later by the resolver: 79
answer time: median 50 ms, p99 4.1 s
payments that disagree with the provider ledgers: 0
```

This was one of the quick recoveries. In other runs atlas was back at 100% only at 55 s, because a sale hit it while it was still slow and it was cut off for longer.

"Look it up, switch if not found" is the one that surprises people. The lookup is honest, and still wrong: the charge was waiting inside the provider and went through two seconds later. *Not found* means "not yet", not "never".

## The rule

A payment may only go to another provider after **proof that the previous one did not charge and never will**. The database enforces it:

```sql
CREATE UNIQUE INDEX one_charge_at_a_time ON attempts (payment_id) WHERE status IN ('open', 'approved');
```

An attempt is written as `open` *before* the request leaves, and closes only with an answer:

| What happened | What it proves | What the router does |
| --- | --- | --- |
| Connection refused, 401, 403, 404, 429 | The charge never started | Next provider |
| 400, 422 | The same, but the order is to blame | Next provider, and this one keeps its good record |
| Approved or declined | The provider decided | Ends there. A declined card is not shopped around |
| Timeout, dropped connection, 5xx, any other error, unreadable body | Nothing | Settles the doubt first |

Settling depends on what the provider promises:

- **It guarantees cancellation by reference**, even if the cancel arrives before the charge. The router cancels. "Cancelled" is proof, so the sale moves on. "Too late, already approved" is good news: the sale is done.
- **It does not.** The router repeats the charge there with the same reference, which the provider must treat as the same charge, and never switches. Square's [cancel by idempotency key](https://developer.squareup.com/reference/square/payments-api/cancel-payment-by-idempotency-key), for example, succeeds without doing anything when it finds no payment, so a success is not proof.

If the provider does not answer that either, the API returns `202 processing` and a separate resolver keeps asking. It never tries another provider: by then the customer has left.

```mermaid
flowchart LR
    S[sale] --> A[open attempt] --> C[charge]
    C -- answered --> E[approved / declined]
    C -- refused at the door --> N[next provider]
    C -- silence --> D[settle]
    D -- proof it will never charge --> N
    D -- it had charged --> E
    D -- silence --> P[202 processing] --> R[resolver] --> D
```

## Who gets the next sale

Each provider's last 20 answers live in Redis. When at least half of them are errors or slower than 1 s (and there are at least 5), the provider is cut off for 5 s. Then it gets 10% of the sales, and the share doubles with every 5 good answers. One bad answer while recovering cuts it again, for twice as long. Past its share, a recovering provider is still tried last, when the others fail.

If every provider is cut off, health is ignored and the preferred order is used, the same idea as Envoy's [panic threshold](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/load_balancing/panic_threshold).

## Decisions

- **Postgres holds what cannot be lost, Redis holds what can.** Payments and attempts need constraints and transactions. Health is written on every sale, shared by all instances and out of date within minutes. If Redis dies, sales continue in the fixed order, though nothing steers them away from a provider in trouble.
- **A crash needs no special path.** The attempt is on disk before the request leaves, so a payment abandoned by `kill -9` looks like any other doubt, and the resolver settles it.
- **A process can come back from a long pause.** Each takeover increases the payment's `lease`, and every write checks it. The old owner finds out it lost the payment instead of opening a second attempt.
- **One connection pool per provider.** With a shared pool, the provider that hangs uses up every connection and takes the healthy ones down with it.
- **Async, because the bad case is waiting.** A slow provider holds hundreds of requests for seconds, and threads would run out first.

## Run it

Needs Docker, Python 3.12 and [Poetry](https://python-poetry.org).

```bash
make install
make demo     # the incident above, takes about a minute and a half, plus the first build
make test
```

`make up` leaves everything running. Two API instances listen on ports 18411 and 18412, the fake providers on 18413.

```bash
curl -i localhost:18411/payments -H 'Idempotency-Key: order-1' -H 'Content-Type: application/json' \
  -d '{"amount_cents": 4990, "currency": "BRL", "card_token": "tok_visa"}'

curl -X PUT localhost:18413/atlas/mode/slow    # or mute, blackout, healthy
curl localhost:18411/providers                 # share of the sales each provider may take
```

`make down` removes everything.

## Reading order

1. [`create_payment.py`](src/charge_once/domain/usecases/create_payment.py): the route of a sale.
2. [`http_provider.py`](src/charge_once/infrastructure/http_provider.py): what each kind of silence proves.
3. [`resolve_stale_payments.py`](src/charge_once/domain/usecases/resolve_stale_payments.py): how doubts end.
4. [`report_outcome.lua`](src/charge_once/infrastructure/report_outcome.lua): cutting a provider off and bringing it back.

## Limits

- **It is as safe as the provider's promise.** `guarantees_cancel: true` on a provider that does not keep it brings the double charge back. When in doubt, leave it `false`: that provider's silent charges wait for an answer instead of moving on.
- **A pending payment can still be charged.** For a provider that cannot guarantee cancellation, settling means repeating the charge. If the first one never arrived, the repeat is what charges the card, maybe hours later. It is still one charge, but the customer must be told that a `processing` payment may go through.
- **Doubt has a deadline.** Providers forget idempotency keys ([Stripe may after 24 hours](https://docs.stripe.com/api/idempotent_requests)), and repeating the charge after that would be a new one. After 23 hours the resolver stops, and the payment stays `processing` for a person to look at.
- **Do not remove a provider with open attempts.** The resolver needs it to settle them.
- **Recovery is counted in sales, not minutes.** A shop with one sale a minute takes over an hour and a half to give a provider 100% again.
- The providers are fake and speak the same format. A real one needs its own adapter.
- No refunds, 3-D Secure, installments, webhooks or merchant login.

For the full-size version of this idea, see [Hyperswitch](https://github.com/juspay/hyperswitch).
