CREATE TABLE payments (
    id uuid PRIMARY KEY,
    idempotency_key text NOT NULL UNIQUE,
    amount_cents bigint NOT NULL CHECK (amount_cents > 0),
    currency text NOT NULL,
    card_token text NOT NULL,
    status text NOT NULL DEFAULT 'processing' CHECK (status IN ('processing', 'approved', 'declined', 'failed')),
    lease integer NOT NULL DEFAULT 0,
    check_after timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX stale_payments ON payments (check_after) WHERE status = 'processing';

CREATE TABLE attempts (
    id uuid PRIMARY KEY,
    payment_id uuid NOT NULL REFERENCES payments,
    provider text NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'approved', 'declined', 'not_charged', 'refused')),
    opened_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX attempts_of_payment ON attempts (payment_id);

-- The rule of the whole project: no second attempt while the first one has, or may have, the money.
CREATE UNIQUE INDEX one_charge_at_a_time ON attempts (payment_id) WHERE status IN ('open', 'approved');
