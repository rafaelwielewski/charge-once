# charge-once

A payment router that switches between providers without charging anyone twice.

Designed by me, implemented with AI coding agents (Claude Code), and validated with an automated test suite.

**Work in progress.** This first part is the foundation: how a payment is stored, and the rule that makes a double charge impossible to record.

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

1. Talking to providers, and what each kind of silence proves.
2. The route of a sale, and settling the ones left in doubt.
3. Cutting off a provider in trouble, and bringing it back little by little.
4. The API, three fake providers and a simulated outage.
