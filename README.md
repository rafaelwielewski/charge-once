# charge-once

A payment router that switches between providers without charging anyone twice.

Designed by me, implemented with AI coding agents (Claude Code), and validated with an automated test suite.

**Work in progress.** Done so far: storing payments, talking to providers, and the whole route of a sale. The API comes last.

## The rule

A provider that did not answer may have charged the card anyway. So a payment may only go to another provider after **proof that the previous one did not charge and never will**. The database enforces it:

```sql
CREATE UNIQUE INDEX one_charge_at_a_time ON attempts (payment_id) WHERE status IN ('open', 'approved');
```

An attempt is written as `open` *before* the request leaves. While it stays `open`, nobody knows where the money is, and a second attempt is refused.

| Attempt | Meaning | Another provider may try? |
| --- | --- | --- |
| `open` | No answer yet, the money may have moved | No |
| `approved` | Charged | No |
| `declined` | The card was refused | No, the payment has ended |
| `not_charged`, `refused` | Proof that nothing was charged | Yes |

## What each answer proves

| What happened | What it proves | Recorded as |
| --- | --- | --- |
| Approved or declined | The provider decided | `approved`, `declined` |
| Connection refused, 401, 403, 404, 429 | The charge never started | `not_charged` |
| 400, 422 | The same, but the order is to blame, not the provider | `refused` |
| Timeout, dropped connection, 5xx, any other error, unreadable body | Nothing | `open` |

An `open` charge has to be settled, and how depends on what the provider promises:

- **It guarantees cancellation by reference**, even if the cancel arrives before the charge. The router cancels. "Cancelled" is proof that nothing was charged and never will be. "Too late, already approved" is good news: the sale is done.
- **It does not.** The router repeats the charge there with the same reference, which the provider must treat as the same charge. Square's [cancel by idempotency key](https://developer.squareup.com/reference/square/payments-api/cancel-payment-by-idempotency-key), for example, succeeds without doing anything when it finds no payment, so a success is not proof.

A refusal while settling refuses that request, and says nothing about the charge sent before it. The attempt stays `open`.

## The route of a sale

```mermaid
flowchart LR
    S[sale] --> A[open attempt] --> C[charge]
    C -- answered --> E[approved / declined]
    C -- refused at the door --> N[next provider]
    C -- silence --> D[settle]
    D -- proof it will never charge --> N
    D -- it had charged --> E
    D -- silence --> P[processing] --> R[resolver] --> D
```

- **A declined card is a final answer.** It is not shopped around.
- **There is a time budget.** When it is over, the router stops trying new providers.
- **The resolver finishes what was abandoned**, by a silent provider or by a process that died halfway. It never tries another provider: by then the customer has left.
- **Each provider has a share of the sales.** A recovering one gets only part of them, and is still tried last when the others fail. If every provider is cut off, health is ignored and the preferred order is used, the same idea as Envoy's [panic threshold](https://www.envoyproxy.io/docs/envoy/latest/intro/arch_overview/upstream/load_balancing/panic_threshold).

## Who may write

The process serving a payment can die, or freeze and come back. Another one then takes the payment over and increases its `lease`. Every write locks the payment and checks that number, so the old owner finds out it lost the payment instead of writing over the new one.

Past a deadline, nobody takes the payment over any more. Providers forget idempotency keys ([Stripe may after 24 hours](https://docs.stripe.com/api/idempotent_requests)), so from then on a person has to look at it.

## Run the tests

Needs Docker, Python 3.12 and [Poetry](https://python-poetry.org).

```bash
make install
make test
make down     # removes the test database
```

## Next

1. Measuring each provider's health, cutting off one in trouble and bringing it back little by little.
2. The API, three fake providers and a simulated outage.
