# Run the receptionist demo

The Persian dashboard and its customer chat work on your computer without a key. Try asking for services, picking a time and confirming a booking. All appointments stay in a private demo calendar.

## Start here

Use Python 3.11 or newer. Open a terminal in the folder containing `run_demo.py`. Setup needs an internet connection to install the packages once.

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

Open [the local dashboard](http://127.0.0.1:8767/demo/). In **گفت‌وگو با منشی**, tick the box to allow storage of your sample messages. Send **خدمات** to list services, then **رزرو** to start a booking. Check the preview before confirming. You can try another visitor in a separate private browser window.

Press Ctrl+C to stop the server. Sessions last 24 hours. Use **شروع دوباره** to reset the current visitor. The SQLite files under `state/public-demo/` belong to this installation. Keep them out of source control and use fictional details.

## Waitlist alerts

In v1.2.0 the main browser chat can tell you when a slot opens. No bot or API key is required.

1. In a fresh session, send **رزرو کوتاهی برای فردا ساعت ۱۶**. Complete the booking and keep the appointment ID. If you choose a different time, use that time in the next message.
2. Send **اگر فردا ساعت ۱۶ برای کوتاهی خالی شد خبرم کن**. Review the date and time, then tap **تأیید اعلان** or send the displayed confirmation phrase with its five-digit code within 10 minutes. An already open slot gets an immediate answer instead of an alert.
3. Check **اعلان‌های من**. Your appointment should still be booked. To release it, send **لغو نوبت کد** followed by the appointment ID from step 1 and confirm the cancellation. The alert code is separate.
4. Leave the tab visible. Look for one **وقت آزاد پیدا شد** message in the chat history. Reload to check that it appears only once. Anyone with access to that calendar can still book the opening.

The demo checks availability about every six seconds. A visible tab with active alerts checks for messages about every seven seconds. Allow both checks to run. The server can add a message while the tab is closed. Return to the same session before it expires to read it. Resetting the demo ends the test.

To try opting out, repeat through step 2 and send **لغو اعلان** before releasing the slot. This stops all alerts in that chat without changing the booking. Browser and private Telegram alerts stay in the chat where you confirmed them.

## Optional integrations

The server reads process environment variables at startup. It does not import a .env file. Use your own credentials and restart after changing them. Keep tokens out of the dashboard, source code and screenshots.

- **OpenAI.** On localhost, set `DEMO_OPENAI_ENABLED=true` and provide `DEMO_OPENAI_API_KEY` through your secret manager. Eligible customer consultations over Telegram or the consent-gated `/demo/api/customer-chat` endpoint can send context to OpenAI and incur charges. The demo pins the model in `public_demo/budget.py` because its cost accounting depends on it. The customer chat on the dashboard uses a separate offline route even when a key is set.
- **Telegram.** Create a dedicated test bot. Set `DEMO_TELEGRAM_USERNAME` to its username without @, set `DEMO_TELEGRAM_TOKEN` to its token, and explicitly set `DEMO_TELEGRAM_ENABLED=true` to start polling. Leave the last setting unset to keep polling off. A mismatched identity or an existing webhook prevents startup of the bot. After verification, use **ادامه در تلگرام** and keep the single-use link private. Use a separate data directory for each bot.

## Running behind HTTPS

Deploy an audited release from [AIONEX Reception](https://github.com/ArtinGhorbanian/aionex-reception/releases). Use `run_demo.py` for the public service. The operator entry point `main.py` is intended for a trusted local machine. Never proxy it or serve the entire repository as static content.

Create a new release directory, install its dependencies and smoke test against an empty, temporary data directory on another port. Back up the current demo state and keep the previous release available for rollback. Test a copy of existing demo data before any upgrade. Keep real credentials and the live data directory outside the release. Never run two Telegram pollers for one token.


Keep one worker bound to 127.0.0.1. Set `DEMO_PUBLIC_ORIGIN` to the exact HTTPS origin without a path and `DEMO_DATA_DIR` to a dedicated writable directory outside the web root. Proxy `/demo/` to `http://127.0.0.1:8767/` and forward the original Host and scheme. Redirect `/demo` to `/demo/`. Set `DEMO_PORT` to change the loopback port.

For compatibility, HTTPS deployments enable the optional model when its dedicated key is present. Set `DEMO_OPENAI_ENABLED=false` to disable it. Only the original AIONEX HTTPS origin has a default Telegram username. Every other deployment needs its own bot. Verify that opening the dashboard creates a secure session cookie scoped to `/demo` and that the browser chat still works before enabling external integrations.
