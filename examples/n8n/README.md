# What if a booking succeeds but the reply gets lost?

Imagine someone taps **Confirm** in Telegram. The booking goes through, then the connection drops. The bot tries again. Should it tell them the slot is taken?

Run [this workflow](booking-retry.json) twice. The second run returns the first decision, even if you stop and restart [the local ledger](ledger.py) between runs. Change just the request ID and you’ll see what a different person trying to book the same slot would get.

## Try it locally

You need Python 3.10+ and a self-hosted n8n process that can reach the same loopback interface. The example uses built-in n8n nodes and Python’s standard library. It has no webhook, credentials, calendar connection or customer records.

1. Download `booking-retry.json` and `ledger.py` from this folder. In the folder containing the script, run `python ledger.py`. Leave that terminal open.
2. In n8n, create a blank workflow. Open the **…** menu, choose **Import → From file** and select `booking-retry.json` once. You should see one connected row of four nodes.
3. Click **Execute** (or **Execute workflow**). Double-click **Explain the outcome** and check its **Output** table. Close the node, then execute the whole workflow again without changing anything.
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

**Running under WSL?** Keep the SQLite file on the Linux filesystem. For example, start the helper with `python3 ledger.py --db "$HOME/booking-sample.sqlite3"`. A slow shared drive can delay a commit past the HTTP timeout.

**Connection refused?** The [HTTP Request node](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.httprequest/) posts to `http://127.0.0.1:8768/reserve`. In Docker, loopback belongs to the container. Use a local n8n process or a helper sharing the worker’s network namespace. A hosted n8n instance cannot reach this local script. Keep the helper private and leave network protections in place.

## Why two IDs?

The request ID identifies one confirmation. Create it when the user confirms, persist it and reuse it across retries. A fresh workflow execution ID would defeat that check. The slot ID identifies the resource and time being reserved. Two different requests can compete for it.

The ledger takes a SQLite write lock before reading either ID. It stores the decision in the same transaction that reserves the slot. A unique index allows only one `booked` row per slot. The response goes out after commit, so a dropped reply can be recovered by asking again with the same IDs.

**Reserve in SQLite** waits up to six seconds per call. If the HTTP node fails, n8n waits one second and retries once with the same IDs. A lost first reply can therefore produce `booked`, `replayed: true`, `created: false` on your very first click. The booking exists. The successful reply came from the second call.

If both calls fail, the workflow stops. Check the helper and run again with the same valid IDs before telling anyone the outcome. A normal `slot_taken` or `key_conflict` decision returns HTTP 200 and never triggers a retry.

Only send the two synthetic fields. The exercise accepts `req_` followed by eight lowercase hexadecimal characters and `slot_` followed by one uppercase letter. Extra fields or malformed IDs return HTTP 400. A storage error returns 503.

## Where this pattern stops

The SQLite row **is** the sample booking. The helper has no authentication, expiry, cancellations, overlapping time ranges or tenant isolation. Any local process with access to the port can submit sample requests. The short IDs are for practice. Use durable opaque identifiers and account-scoped keys in an actual system.

A separate Google Calendar call or Telegram message can still fail after commit. If you need that handoff, write a pending delivery record in the booking transaction, retry it with a stable provider key where supported, and reconcile uncertain results. A branch that only runs when `created` is true could miss the original notification if the response was lost.

## Verification

Tested with self-hosted **n8n 2.50.20** and Node.js 24.24.0 on Linux. In the editor, a test helper closed the connection just after SQLite committed. The workflow retried once and read the saved booking. Dropping both replies stopped the workflow with a visible error. Rerunning it after restoring the connection returned the original booking. Each database contained one reservation.

The n8n CLI also ran the six cases above across helper restarts. Two additional test workflows sent six simultaneous requests each. A shared ID produced one new booking and five replays. Six distinct IDs for the same slot produced one booking and five refusals.

**Quick local check without n8n.** With Node.js on your path, run `python -B check_example.py` from this folder. It checks the workflow and retry settings, simulates a dropped reply, runs the final JavaScript, restarts the HTTP helper on temporary ports and races six workers. It uses a temporary database.
