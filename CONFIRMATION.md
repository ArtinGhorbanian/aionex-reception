# Which appointment did the customer agree to?

A cancellation can succeed at the API level and still cancel the wrong visit.

A customer asks to cancel a 14:00 haircut. While the confirmation is on their screen, the desk moves the appointment to 15:00. The record still has the same ID. A check that only asks “does this ID belong to this customer?” will pass.

Here is the small test I use to catch it.

## Replay the interruption

With the dependencies installed, run this from the repository root.

```sh
python -m unittest -v tests.test_browser_demo.BrowserDemoTests.test_manager_edits_invalidate_browser_approval_in_both_directions
```

The test uses the real HTTP handlers and a temporary SQLite store. It creates two isolated visitors, uses synthetic customer data and blocks the model client. No Telegram account is needed.

| Step | What the customer sees or sends | What to check in storage |
| --- | --- | --- |
| 1 | A summary for a haircut at 14:00 | No appointment yet |
| 2 | The desk changes the price to 640,000 tomans and the duration to 45 minutes. The old confirmation arrives. | No appointment and no new customer profile |
| 3 | The customer sees the revised terms and sends `تایید نهایی ۲` | One appointment from 14:00 to 14:45 at the revised price |
| 4 | The customer asks to cancel. Before their reply arrives, the desk moves the appointment to 15:00. | Same ID, new start time |
| 5 | The old cancellation confirmation arrives twice. | The 15:00 booking is still active |
| 6 | The customer explicitly confirms the revised cancellation with `تایید لغو ۲` | Only that appointment is cancelled. The second visitor still has an empty calendar. |

Those numbers are test fixtures. They aren't a price list or a report from a live salon.

## Three checks that answer different questions

**Who can act?** A web visitor can only use bookings linked to that conversation. Matching a phone number can help identify a customer record, but it doesn't prove ownership of every appointment on the record. See [the ownership tests](tests/test_demo_ownership.py).

**What did they approve?** The assistant keeps the terms shown to the customer. A material change requires a new preview and confirmation. Replaying a previously valid message cannot approve a different offer. See [the booking and cancellation tests](tests/test_assistant.py).

**Has the write already happened?** A request ID ties a retry to the original booking. When a booking commits but saving its chat receipt fails, the assistant can recover that booking before handling a new draft. Creating a customer and reserving the slot share a transaction. See [the recovery test](tests/test_assistant_audit.py) and [rollback tests](tests/test_store_transactions.py).

## One more experiment

Run `python -m unittest tests.test_assistant_multiuser` to see two customers contend for the same slot. A different failure mode needs a different assertion. Here the question is how many reservations exist after both requests finish.

These checks cover the local store and HTTP paths. They cannot establish how an external calendar behaves during an outage. For manual checks on a real integration, start with a separate test calendar and [the booking test worksheet](https://aionex-ai.com/guides/booking-chatbot-testing/).
