# Going live

This guide puts the Moniguard merchant service on one server with HTTPS, email, payments and
backups. Choosing the host, the domain, the email provider and the Paystack account are the
owner's decisions; nothing here signs up for anything.

## 1. What you need

- A Linux server (Ubuntu 24.04 is fine) with 2 GB of memory or more and Docker installed. One
  small server handles the speed check numbers in the README (about 15 orders a second per core
  with 5,000 earlier orders on file). Merchants' customer data is personal data under the Nigeria
  Data Protection Act; if a merchant needs it kept in Nigeria, pick a host with a Nigerian data centre.
- A domain or subdomain, such as `moniguard.yourdomain.com`, with an A record pointing at the server.
- Ports 80 and 443 open. Close everything else except SSH.
- Optional to start, needed before customers: an SMTP account and a Paystack account.

## 2. Start it

```bash
git clone https://github.com/ikebude/MLOps-Fraud-Detection.git
cd MLOps-Fraud-Detection
cp deploy/.env.example deploy/.env
chmod 600 deploy/.env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # paste as MONIGUARD_HASH_KEY
nano deploy/.env            # domain, public address, hash key, admin email, SMTP, Paystack
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```

The app refuses to start without a proper `MONIGUARD_HASH_KEY` and an `https://` public address,
so a server can't go live with development settings by mistake.

Caddy gets the HTTPS certificate by itself within a minute. Open `https://<your domain>/`, sign up
with the admin email, and check the Admin page.

The app container runs as a non-root user on a read-only file system with no extra Linux
privileges. Everything it keeps (accounts, each business's orders, backups) is in the `app-data`
volume.

## 3. Settings to check before real merchants

| Setting | Why |
|---|---|
| `MONIGUARD_PUBLIC_URL` | Links in emails and Paystack's return address use it. |
| `MONIGUARD_HASH_KEY` | Scrambles phone numbers and addresses. Never change it once orders are in: new orders would stop matching earlier ones. Keep a copy somewhere safe. |
| `MONIGUARD_ADMIN_EMAILS` | Only these people see the Admin page. |
| `MONIGUARD_ALLOW_SIGNUP` | `0` while you only want invited pilot merchants. |
| `MONIGUARD_SMTP_*` | Without them, password resets, invitations and review reminders never arrive. |
| `MONIGUARD_PAYSTACK_SECRET_KEY` | Test key first; live key only after a full test payment. In Paystack's dashboard, set the webhook to `https://<your domain>/v1/billing/paystack/webhook`. |
| `MONIGUARD_BILLING_ENFORCE` | `1` when you start charging. |
| `MONIGUARD_PAYSTACK_WEBHOOK_SECRET` | The webhook signing secret (`whsec_...`) from Paystack's webhook settings. The server then checks the newer `Paystack-Signature` header and refuses calls over five minutes old; the older header still works as a fallback. |
| `MONIGUARD_PRICE_GROWTH_NGN`, `MONIGUARD_PRICE_SCALE_NGN` | The real monthly prices. A year paid at once costs ten months. |
| `MONIGUARD_ENV` | `production` hides the developer API pages (`/docs`). |
| `MONIGUARD_LEGAL_*`, `MONIGUARD_SUPPORT_EMAIL`, `MONIGUARD_DATA_LOCATION` | Fill in the Terms, Privacy and Refunds pages (`/legal/terms` and so on) and `/.well-known/security.txt`. Paystack's go-live review looks for these pages. They say "Draft" until `MONIGUARD_LEGAL_REVIEWED=1`, which you set after a lawyer has read them. The refund window (`MONIGUARD_REFUND_DAYS`, 7 by default) is your decision. |

## 4. Backups, reminders and emails

The `jobs` container does the regular work by itself, with no crontab:

- every 5 minutes it sends waiting emails, and reminds owners 7, 3 and 1 days before a paid plan
  ends (plans are paid ahead and don't renew by themselves), and once when it has stopped;
- every night at 02:00 Lagos time it backs up accounts and every business's orders, keeps the
  newest 14, then opens the new archive and checks each database in it is whole;
- every day at 08:00 it emails teams whose orders have waited over an hour for review.

Check it is running with `docker compose -f deploy/docker-compose.yml logs jobs`.

Copy the newest backup somewhere else as well (another server, or object storage), because a
backup on the same disk is lost with the disk. The archives are in `backups/` in the `app-data`
volume.

To restore: stop the app, unpack an archive, and copy `control.db` and the `workspaces` folder
into the `app-data` volume (`/var/lib/moniguard`), then start the app again. Practise this once
before you need it.

## 5. Updates

```bash
git pull
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```

New database columns and tables are added automatically on start. Take a backup first.

## 6. Keep an eye on it

- `https://<your domain>/health` answers `{"status": "ok", ...}`. Point a free uptime checker at it.
- `docker compose -f deploy/docker-compose.yml logs -f app` shows the server log.
- The Admin page shows businesses, plans, orders this month, people and emails.

## 7. Before charging money

- Terms of service, a privacy policy and a refund policy on your website. The privacy policy has
  to say that merchants send customers' phone numbers and addresses, and that Moniguard keeps only
  scrambled versions of them.
- A data processing agreement merchants sign, since they share their customers' data with you.
- Real prices in `deploy/.env`.
- One full payment with Paystack's test key, then switch to the live key.
- A security test by an outside firm (see `docs/SECURITY.md`).

## Running more than one server

This setup is one server and one app process, which is the simplest thing that works. Before
running several, move the rate-limit counters to Redis and the databases to Postgres; both are
noted in `docs/SECURITY.md`.
