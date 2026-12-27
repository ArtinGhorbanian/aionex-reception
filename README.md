# AIONEX Reception

[فارسی](README.fa.md) · [Try the hosted demo](https://aionex-ai.com/demo/) · [Download the source](https://github.com/ArtinGhorbanian/aionex-reception/releases/latest)

A Persian-speaking receptionist for a salon, built with Python, FastAPI and SQLite. A customer can ask for a time in chat. The person at the desk sees the appointment on the calendar and can pick up the conversation.

One detail I care about is what happens **between** the offer and the reply. A customer sees a price for a haircut. While they’re typing, the salon changes the price. Should the old confirmation book the new service?

Here it brings up a new quote. The customer has to confirm that version. The same rule protects an appointment that moves while someone is trying to cancel it.

## Start with a question

Try **کوتاهی مو چقدر درمیاد و چقدر طول می‌کشه؟** (“How much is a haircut and how long does it take?”). Then ask **فردا عصر چی؟** (“What about tomorrow evening?”). If you see several choices, reply **دومی** (“the second one”). The receptionist checks the time again before booking. If the time is taken, you can ask for one alert when it opens.

The **گزارش پذیرش** panel lets the desk copy a shift summary or download an eight-row CSV. It covers the seven days through today and lists tomorrow separately. The figures come from the appointment book. Only recorded payments on completed visits count as receipts. Customer names and phone numbers stay out of both exports.

**Using n8n?** [The n8n example](examples/n8n/README.md) walks through retries and two customers competing for the same slot.

## Try that conversation

Open the [demo on AIONEX](https://aionex-ai.com/demo/) or run the sandbox below. The interface and example conversation are in Persian. Use made-up details.

1. In **گفت‌وگو با منشی**, accept storage of your sample messages. Send **رزرو کوتاهی برای فردا** (a haircut tomorrow), pick a time and follow the prompts.
2. Pause at the booking summary. In the service list, change the price or duration of the haircut. Return to the chat and send the original confirmation.
3. Look for an updated summary and a new confirmation phrase. Check the calendar before and after sending it. Repeat the same confirmation once more. There should be one appointment.

The hosted build can lag behind a release. To reproduce a specific version, use its download and the [executable example](tests/test_browser_demo.py).

## See a waitlist alert in v1.2.0

You can play both sides in a fresh demo. In the browser chat, book a haircut for tomorrow at 16:00 and keep the appointment ID from the receipt.

1. Send **اگر فردا ساعت ۱۶ برای کوتاهی خالی شد خبرم کن** (“Let me know if 4 pm opens up tomorrow for a haircut”).
2. Check the preview. Within 10 minutes, tap **تأیید اعلان** or send the exact phrase with the five-digit code shown. **اعلان‌های من** lists active alerts. **لغو اعلان** stops all alerts in this chat and leaves appointments in place.
3. To free the slot, send **لغو نوبت کد** followed by your actual appointment ID. Check the time and confirm the cancellation when prompted.

Keep the chat open. **وقت آزاد پیدا شد** should appear once in the history after the next checks. The time stays available to others until someone books it. [Timing and delivery details](DEMO.md#waitlist-alerts).

## Run locally

Use Python 3.11 or newer. Unzip the download or clone the repository. Open a terminal in the folder containing `requirements.txt`. The first install downloads dependencies.

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_demo.py
```

**macOS or Linux**

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python run_demo.py
```

Visit [the sandbox](http://127.0.0.1:8767/demo/). The browser chat runs locally without an API key. Each visitor has a separate sample calendar. Stop the server with Ctrl+C.

### Run your own salon

Use the same environment. On Windows replace `python` below with `.\.venv\Scripts\python.exe` if you haven't activated it.

```sh
python main.py --offline --without-bot
```

At [the manager sign-in](http://127.0.0.1:8766/) create a password of at least 12 characters. Review working hours and services, then try **ثبت نوبت** with a fictional name and an open time. Set a separate password in the manager account settings to enable the [receptionist workspace](http://127.0.0.1:8766/receptionist/). Keep both workspaces on the local machine.

| Entry point | Who uses it | Where data goes |
| --- | --- | --- |
| `run_demo.py` | Visitors exploring a temporary salon | `state/public-demo/` by default, with separate 24-hour sessions |
| `main.py` | The manager and the front desk | `runtime/salon/` by default, persistent across restarts |

The two entry points use [the same booking logic](salon/assistant.py). They have different routes, accounts and storage. Keep both data folders private.

## Optional connections

The offline commands above are enough to try booking. For the full app, copy [.env.example](.env.example) to `.env` and fill in only the services you intend to use. Restart after changes.

- **OpenAI** — Set `OPENAI_API_KEY` and run `python main.py --without-bot` for model-assisted features in the app.
- **Telegram** — Give a dedicated test bot's token to `TELEGRAM_BOT_TOKEN` and run `python main.py --with-bot`. Use a single polling process for that bot.
- **Google Calendar** — Optional sync requires authorized user credentials for your own calendar. Keep the authorized-user JSON in `GOOGLE_TOKEN` on a single line and select `GOOGLE_CALENDAR_ID`. Test with a separate calendar first.

For an existing phone-only waitlist entry, start the salon bot and select **دعوت به اعلان** → **ساخت دعوت خصوصی** at the desk. Share the one-use `/wait <token>` command privately with that customer. They opt in by sending it to the indicated bot in a private chat within 15 minutes. A phone number alone gives no permission to contact them. The app sends no SMS.

The salon bot checks roughly every 10 seconds, or at most once a minute with a connected calendar. Manual takeover pauses automatic delivery. If Telegram might have received a message but returned no receipt, the app marks delivery as unknown and skips automatic retries. Check with the customer before issuing another invitation.

Connected services may receive customer content and incur charges. Use test data and obtain consent before using real conversations. Never commit credentials, uploaded documents, calendar files or customer records. [Demo settings and deployment notes](DEMO.md) cover the separate environment for a hosted sandbox.

## Check the behavior

[Walk through a late cancellation, one database assertion at a time](CONFIRMATION.md).

```sh
python -m unittest tests.test_browser_demo tests.test_demo_ownership
python -m unittest discover -s tests -t .
```

The [ownership tests](tests/test_demo_ownership.py) show why a phone number alone cannot grant access to another person's appointment. The [concurrency tests](tests/test_assistant_multiuser.py) put two customers in contention for one time slot.

Built by [Artin Ghorbanian](https://artinghorbanian.com/) at [AIONEX](https://aionex-ai.com/). Vazirmatn is distributed under its [SIL Open Font License](manager/assets/Vazirmatn-LICENSE.txt).
