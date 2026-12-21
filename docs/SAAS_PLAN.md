# Moniguard as a service: the plan

Moniguard's scoring core is solid on synthetic data (see the README). What a merchant can't do
yet is sign up, send orders, review the risky ones and pay. These stages close that gap, each as
its own pull request with its own tests.

| Stage | What a merchant gets | Main work |
|---|---|---|
| 1. Clean house | Nothing visible | Remove leftovers, Dependabot, this plan |
| 2. Merchant service | Sign up, a workspace per business, API keys, scoring that remembers past orders, a review queue and outcomes | `src/saas/`: accounts, per-merchant order history, scoring with history, decisions and labels |
| 3. Web app | A console to see orders, work the review queue, set thresholds, manage team and keys | Plain web app with a strict content security policy, browser tests |
| 4. Security and speed | Limits against abuse, a written security review, measured speed | Rate and body limits, pen-test style tests, load check in CI |
| 5. Email and billing | Invitations, password reset, plans paid through Paystack | Email outbox, Paystack checkout and signed webhooks |
| 6. Going live | One-command deployment with HTTPS and backups | Docker image, Caddy, backups, guide |

## The biggest product gap: memory

`/v1/score` today scores each order alone, so features such as "how many accounts share this
device" are always 1. On the same test set that costs PR-AUC 0.959 → 0.837 (see `reports/metrics.json`,
`serving_path`). Stage 2 keeps each merchant's past orders and scores a new order together with
the related history, so those features mean what they meant in training.

## What stays as it is

The Docker Compose research stack (Kafka, Airflow, MLflow, Postgres, Prometheus, Grafana) and the
Flask analyst dashboard under `moniguard/` keep working as they do. The service in `src/saas/` is
the path for paying merchants: one container, no Kafka or Airflow needed.

## Open points for the owner

- Confirm your employment terms leave you free to sell your own fraud-checking product.
- Rotate the Oracle credentials on the `Oracle-Development` branch, then delete that branch and `Main-IIIIIIIIII` (both still hold old code from before this repo was cleaned).
- Choose the host, domain, email provider and Paystack account when going live.
