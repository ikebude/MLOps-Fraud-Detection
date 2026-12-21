# Moniguard service: security review

Scope: the merchant service in `src/saas/` and the web app in `web/` (stages 2 to 4). The Docker
Compose research stack and the Flask analyst dashboard under `moniguard/` are out of scope here;
they have their own audit in `tasks/AUDIT_2026-11-01.md`.

This is a review written alongside the code, with tests for each control. It is not a substitute
for a test by an outside firm before real merchants' customer data goes in.

## What we protect, and from whom

| Asset | Why it matters |
|---|---|
| Each merchant's orders | Customer phone numbers and addresses; commercial data |
| API keys and sessions | Whoever holds one can score orders and read results for that business |
| Decision lines and reviews | Changing them lets fraud through or blocks good customers |
| The model | Abuse of the scoring endpoint can probe it or run up cost |

Attackers considered: another merchant on the same server; someone with a leaked or guessed key;
an analyst trying to do owner work; a stranger on the internet; a script flooding the service.

## Controls, and the test that checks each

| Risk | Control | Test |
|---|---|---|
| One merchant reads another's orders | Every order lives in that business's own database file; the workspace comes from the key or from a membership check, never from the request alone; "not yours" and "doesn't exist" give the same answer | `test_one_merchant_cannot_reach_another_merchants_orders`, `test_the_same_transaction_id_at_two_merchants_stays_separate` |
| A key is used to run the account | Keys only reach order endpoints; account, team, keys, settings and admin need a signed-in person | `test_api_keys_cannot_manage_the_account` |
| An analyst does owner work | Owner-only checks on keys, team, lines and the activity log; admin pages need an admin email set on the server | `test_analysts_cannot_do_owner_work_and_users_cannot_do_admin_work` |
| Guessed or old credentials | Keys and session tokens are random, stored only as SHA-256 hashes; revoke and sign-out take effect at once | `test_made_up_credentials_get_nothing`, `test_signed_out_and_revoked_credentials_stop_working` |
| Password guessing | scrypt hashes; 5 wrong passwords lock that email for 15 minutes; 10 sign-in or sign-up calls a minute per address | `test_password_guessing_is_cut_off`, `test_sign_in_and_sign_up_are_rate_limited_per_address` |
| Flooding the scorer | 600 scores a minute per business and per address (both settable), with Retry-After | `test_scoring_is_rate_limited_per_merchant` |
| Huge or odd requests | 256 KB body limit; strict schema that rejects unknown fields, out-of-range numbers and control characters in ids | `test_oversized_and_malformed_bodies_are_refused` |
| SQL injection | Every query uses bound parameters; filters only accept listed values | `test_injection_text_is_stored_as_text` |
| Customer data at rest | Phone numbers and addresses are stored only as keyed hashes, different per business; the server secret is `MONIGUARD_HASH_KEY` | `test_secrets_are_never_stored_or_shown_in_plain` |
| Script injection in the web app | No inline scripts or styles; a content security policy that allows only this site's own files; every value is put into the page as text | `test_app_is_served_with_a_strict_content_policy`, `test_pages_have_no_inline_code_and_never_write_html` |
| Clickjacking, sniffing, caching | `X-Frame-Options: DENY`, `frame-ancestors 'none'`, `nosniff`, `no-referrer`, HSTS, `Cache-Control: no-store` on the API; no cross-origin access | `test_every_response_carries_the_safety_headers_and_no_cors` |
| A business that misbehaves | Admins can suspend it; its keys and people stop working at once, and it's logged | `test_suspending_a_business_stops_its_keys_and_people` |
| Error pages that help an attacker | Errors give a short message, never a stack trace, query or path | `test_errors_do_not_leak_internals` |
| Not knowing who did what | Sign-ins, failed sign-ins, key and team changes, line changes and reviews are logged with the person | `test_saas_service.py`, Activity page |

## Known limits

- **One server.** Data is in SQLite files on one machine, and rate limits are counted in memory.
  Running several copies needs a shared database and a shared counter (stage 6 notes this).
- **No two-step sign-in yet.** Passwords only. Worth adding before large merchants join.
- **Email is not confirmed yet.** Invitations, password reset and email confirmation come in stage 5.
- **Hash key.** If `MONIGUARD_HASH_KEY` is not set, a development default is used. Going live
  requires a long random value, kept out of the repository (stage 6 checks this at start-up).
- **Hashes, not encryption.** A hashed phone number can be matched by someone who has the server
  secret and guesses the number. The database files and backups must be kept private.
- **The model can be probed.** A merchant can learn which inputs raise a score. Rate limits slow
  this; it can't be stopped entirely for any scoring service.
- **No outside test yet.** Before real customer data, book a test by an outside firm.
