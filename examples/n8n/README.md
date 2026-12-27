# What if a booking succeeds but the reply gets lost?

Imagine someone taps **Confirm** in Telegram. The booking goes through, then the connection drops. The bot tries again. Should it tell them the slot is taken?

Run [this workflow](booking-retry.json) twice. The second run returns the first decision, even if you stop and restart [the local ledger](ledger.py) between runs. Change just the request ID and you’ll see what a different person trying to book the same slot would get.

## Try it locally

You need Python 3.10+ and a self-hosted n8n process that can reach the same loopback interface. The example uses built-in n8n nodes and Python’s standard library. It has no webhook, credentials, calendar connection or customer records.

1. Download `booking-retry.json` and `ledger.py` from this folder. In the folder containing the script, run `python ledger.py`. Leave that terminal open.
2. In n8n, create a workflow and choose **Import from File** from the workflow menu. Select `booking-retry.json`.
3. Click **Execute workflow**. Open **Explain the outcome** to see the result. Run again without changing anything.
4. In **Choose sample IDs**, edit the two strings to try the remaining rows below. Execute the whole workflow after each edit.

| Run | Request ID | Slot | Status | Replayed | Created |
| --- | --- | --- | --- | --- | --- |
| First confirmation | `req_00000001` | `slot_A` | `booked` | false | true |
| Same confirmation again | `req_00000001` | `slot_A` | `booked` | true | false |
| Same key, changed selection | `req_00000001` | `slot_B` | `key_conflict` | false | false |
| Different request for A | `req_00000002` | `slot_A` | `slot_taken` | false | false |
| Retry of that refusal | `req_00000002` | `slot_A` | `slot_taken` | true | false |
| New request for B | `req_00000003` | `slot_B` | `booked` | false | true |

These results assume a fresh database. Stop the script with Ctrl+C. To keep the old results and start a fresh exercise, run `python ledger.py --db another-sample.sqlite3` with an unused filename.

**Connection refused?** The [HTTP Request node](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.httprequest/) posts to `http://127.0.0.1:8768/reserve`. In Docker, loopback belongs to the container. Use a local n8n process or a helper sharing the worker’s network namespace. A hosted n8n instance cannot reach this local script. Keep the helper private and leave network protections in place.

## Why two IDs?

The request ID identifies one confirmation. Create it when the user confirms, persist it and reuse it across retries. A fresh workflow execution ID would defeat that check. The slot ID identifies the resource and time being reserved. Two different requests can compete for it.

The ledger takes a SQLite write lock before reading either ID. It stores the decision in the same transaction that reserves the slot. A unique index allows only one `booked` row per slot. The response goes out after commit, so a dropped reply can be recovered by asking again with the same IDs.

Only send the two synthetic fields. The exercise accepts `req_` followed by eight lowercase hexadecimal characters and `slot_` followed by one uppercase letter. Extra fields or malformed IDs return HTTP 400. A storage error returns 503. On a timeout or storage error, keep the same input and check the outcome before confirming anything.

## Where this pattern stops

The SQLite row **is** the sample booking. The helper has no authentication, expiry, cancellations, overlapping time ranges or tenant isolation. Any local process with access to the port can submit sample requests. The short IDs are for practice. Use durable opaque identifiers and account-scoped keys in an actual system.

A separate Google Calendar call or Telegram message can still fail after commit. If you need that handoff, write a pending delivery record in the booking transaction, retry it with a stable provider key where supported, and reconcile uncertain results. A branch that only runs when `created` is true could miss the original notification if the response was lost.

## Check the example without n8n

With Node.js on your path, run `python -B check_example.py` from this folder. It checks the workflow structure and field mappings, runs the final JavaScript with a single input, restarts the HTTP helper on temporary ports and races six workers for one slot. It uses a temporary database. Import and execution in the n8n editor are separate checks.
