# Customer checkout and owner review

Local implementation aligned on 29 November 2026 with the paired Brandora
Backend. This is not a statement about the currently deployed Railway version.

## Customer flow

The existing `/v2/ai/respond` flow reads scoped catalog evidence and the
persisted `get_conversation_history.data.orderDraft`. Product selection, customer
name, international contact phone and shipping address are collected into a
draft. A new draft starts at revision 1; each change advances the Backend's
latest revision and clears the confirmation snapshot. `purchaseDraft` remains
the separate, backward-compatible owner-suggestion contract.

The Backend canonicalizes prices/labels, persists `Message.aiMeta.orderDraft`,
and sends the final summary with a Backend-generated confirmation snapshot.
The AI never generates a replacement snapshot or treats its own subtotal as
the selling total. It uses the exact persisted snapshot and revision on the
next customer's explicit confirmation.

The only added tool is a narrowly scoped pending-order operation:

```json
{
  "tool": "confirm_customer_order",
  "arguments": {
    "draftRevision": 4,
    "confirmationSnapshot": "<64 lowercase hex characters from Backend history>",
    "items": [
      {
        "productId": "10000000-0000-4000-8000-000000000004",
        "variantId": "10000000-0000-4000-8000-000000000005",
        "quantity": 2
      }
    ],
    "customerName": "Synthetic Customer",
    "customerPhone": "201000000001",
    "shippingAddress": "12 Synthetic Street Cairo",
    "notes": null
  }
}
```

The existing service bearer credential and unchanged signed `X-AI-Context` are
required. Scope IDs are derived from that context, never added to arguments.
The default BackendClient still permits only six read tools; canonical
conversation integration explicitly enables this seventh operation. It is
called by deterministic checkout handling, never by a model-generated command.
No approval, rejection, stock, catalog or account write tool is exposed.

Successful Backend data:

```json
{
  "created": true,
  "orderId": "10000000-0000-4000-8000-000000000900",
  "status": "PENDING_APPROVAL",
  "total": "500.00"
}
```

Only then may the AI say the order is registered and set draft stage
`CONFIRMED`. This means customer checkout was registered, not that the owner
approved fulfillment. The response echoes the validated `confirmedOrder`
payload (the request without `draftRevision`) for Backend reply persistence.
The Backend atomically acknowledges/creates the same pending order and saves
its own final reply, rather than trusting a model-written success claim.

`created:false` with `PRICE_CHANGED`, `OUT_OF_STOCK`, `STALE_CONFIRMATION`, etc.
returns the draft to `COLLECTING` with an incremented revision and no snapshot.
The next complete summary must be reviewed and confirmed anew. Authorization
errors fail closed. After an unknown transport outcome, the AI does not announce
success or mint another identity: it returns the same `confirmedOrder` attempt
to Backend persistence, which obtains the definitive idempotent result. The
transport client itself never retries writes.

Different messages confirming the same snapshot return the same order ID.
Retries may return an order's current `IN_PROGRESS`, `COMPLETED` or `CANCELLED`
status; the response must not describe those as newly pending. A saved terminal
draft is not reconstructed into another cart from older customer prose.

Backend rechecks tenant/customer/source identity, catalog membership, active
status, exact current prices and tracked stock. It requires the confirming
summary to have been persisted before the customer confirmation and have a sent
delivery status. Ambiguous mixed text such as `تمام بس غير اللون` is not a
confirmation. Accepted full phrases are synchronized by an offline cross-language
test. Egyptian national phone input is normalized to international digits;
customer fields use explicit labels such as `اسمي`, `رقمي`, `عنواني`, `my name
is`, `my phone is`, and `my address is`. Ambiguous/unrecognized fields require
clarification rather than invented values.

## Owner edit and inventory

The owner sees the existing Order in `PENDING_APPROVAL`. Existing authenticated
Backend owner endpoints can replace the complete items list, change quantities
and override selling prices before approval. Customer/conversation/address
snapshots are preserved. Approval/rejection/completion/cancellation remain
Backend-owned; the AI cannot execute them. Pending creation and owner editing
do not reserve or deduct stock. Existing approval performs the inventory change.

Address validation is textual, not geocoding. Existing Orders totals remain
`subtotal == total` in EGP; checkout does not invent delivery charges, discounts
or payment confirmation. Existing bounded catalog/history/request budgets remain;
a cart that cannot be fully revalidated is clarified rather than truncated.

## Rollout and local verification

The Backend requires additive migration
`20261129000000_customer_checkout_snapshots`. No migration is executed by these
verification tools. For a later approved rollout: apply the additive migration,
deploy the compatible AI (it preserves owner-only behavior on an older Backend),
then deploy the Backend checkout integration. An old strict AI history parser
must not be paired with the new Backend history field during rollout.

Use the already-installed development dependencies, with no real credentials:

```powershell
$env:APP_ENV='local'
$env:AI_PROVIDER='rules'
$env:PYTHON_DOTENV_DISABLED='1'
$env:BRANDORA_BACKEND_ROOT='<absolute path to a built local Backend>'
python -m pytest -q
python -m compileall -q app main.py tools
python tools/verify_current_backend.py --backend-root $env:BRANDORA_BACKEND_ROOT
```

`tests/test_customer_checkout.py` drives the real signed AI HTTP route through
MockTransport into real compiled Backend checkout/message/Orders services, with
synthetic in-memory persistence. It covers one pending creation, owner editing,
tenant isolation, lost/repeated confirmations, real catalog price/stock changes,
shipping revisions, cancellation of drafts and post-approval edit rejection.
It starts no database/server and sends no real WhatsApp/model request.
Without `BRANDORA_BACKEND_ROOT`, only the optional cross-language cases are
skipped; protocol/unit tests still run. PostgreSQL engine contention, live Groq,
Meta delivery and deployed source/credentials remain separate release checks.
