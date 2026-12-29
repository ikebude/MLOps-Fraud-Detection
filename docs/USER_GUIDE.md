# Using Moniguard

A short guide for shop owners and their teams. Owners can do everything here; analysts can score,
review and record what happened.

## 1. Send orders

- **From your store or app:** an owner creates an API key on **API keys**, and your developer sends
  each order to `POST /v1/orders/score` before dispatch.
- **By hand:** **Check an order** scores one order you took on WhatsApp or Instagram.
- **Your history:** on **Settings → Bring your past orders**, import a CSV of past orders with what
  happened to them (paid or fraud, delivered or refused). Dates like `03/09/2026`, amounts like
  `N25,000` or `30k`, and phones written `0803…` or `+234…` are all read. Imported orders aren't
  scored and don't count towards your plan.

## 2. Act on the next step

Each order shows a score from 0 to 1000, the reasons, and one next step:

| Next step | What to do |
|---|---|
| Approve and ship | Ship it. |
| Confirm on WhatsApp before dispatch | Press **Open in WhatsApp** (or **Copy message**), send the ready message, ship when they reply. |
| Ask for the delivery fee first | Send the message; dispatch once the fee is paid, and collect the rest on delivery. |
| Ask for a deposit first | The same, with a deposit. |
| Payment before dispatch | Ship only once the full amount is in your account. |
| Don't ship | The score is in your block band. |

Two rules sit beside the score: a **known good customer** (two delivered and paid orders on the same
phone, none failed) is shipped unless the score is in the block band, and a phone with **three
failed deliveries** pays before dispatch.

**Bank transfers and USSD:** check your bank app or statement, then press **The money is in our
account**. A screenshot, receipt or SMS alert is not proof; fake ones are common. The Overview
lists transfers still waiting for this check.

## 3. Review queue

Orders that scored above your review line wait on **Review queue**. Open one, add a note of what you
checked (for example, "called the customer"), and approve or reject. Reviews are made by named
people, so the record shows who decided. Each morning, people with orders waiting get an email.

## 4. Record what happened

On each order:

- **Delivery:** delivered and paid, refused at the door, no answer, rescheduled, or returned. These
  build known good customers and three-strike phones.
- **How did it end?** Customer paid, or it was fraud. These fill in **How well it's catching fraud**
  on the Overview and the what-if check. They are kept for a future retrained model; nothing
  retrains by itself yet.

## 5. Settings

- **Decision lines:** where review and don't ship start, and where the pay-on-delivery steps start.
  Press **Check against the last 30 days** first to see how many orders each line would have sent to
  review or blocked, and how many known frauds and good customers that would have caught or stopped.
- **Overview warnings:** when today's share of orders sent to review or blocked is double the usual,
  check for a fraud wave or a busy season with bigger baskets before you change your lines.

## 6. Your plan

**Plan and billing** shows usage and lets owners pay through Paystack for 1, 3 or 12 months (a year
costs ten months). Plans don't renew by themselves: owners get an email 7, 3 and 1 days before the
end. When a plan ends the business moves to the free plan and nothing is deleted.

## 7. Your data, your choice

- **Your account → Where you're signed in:** end a sign-in on a lost phone or shared computer.
  Sign-ins also end after 30 minutes without use.
- **Settings → Download everything:** a zip with every order and its decisions, your settings, team
  and activity log. Phones and addresses show as "on file" because Moniguard only ever kept them as
  hashes.
- **Activity → Download as CSV:** who did what, when and from where.
- **Settings → Close this business**, and **Your account → Delete your account**.

The Terms, Privacy and Refunds pages are linked at the bottom of the menu.
