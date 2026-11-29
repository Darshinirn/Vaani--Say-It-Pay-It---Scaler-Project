# Vaani: voice-first banking for blind and low-vision users (prototype)

Speak to check your balance, hear recent payments (with status), find a person or shop, and send money, in
**Malayalam, English or Manglish**. Vaani answers aloud in the language each user chooses at sign-up.
**Test money only. No real bank, no real SMS, no biometrics.**

## Start it (one command)

```bash
docker compose up --build
```
Open **http://localhost:8000**. It starts and shows the main screen **without a `.env` file and without any key**.

To turn on Whisper (accurate Malayalam speech recognition) and the server voice:
```bash
cp .env.example .env        # then put your key in OPENAI_API_KEY=
docker compose up --build
```
Without a key the home screen says "Voice recognition: browser" and Vaani uses the browser's own speech.
With a key it says "Voice recognition: Whisper". Use **Chrome** (Android Chrome is best for Malayalam voices).

No Docker? `pip install -r requirements.txt` then `python -m uvicorn app:app --port 8000`.

## How a new user signs up
1. Vaani greets in **English**. Enter **any 10-digit mobile number** (no test numbers are shown).
2. Enter the demo code **1234** on the keypad (clearly labelled TEST MODE; no SMS is sent).
3. Vaani lists the **fictional bank accounts** made for that number and reads them out.
4. Choose **the language you will speak** (Malayalam / English / both mixed), **the language Vaani replies in**
   (Malayalam / English) and **the speed of Vaani's voice**. "Hear a sample" plays it at that speed.
5. Confirm your name, optionally add an emergency contact, create a 4-digit PIN on the keypad.
From then on Vaani speaks in the chosen reply language. Saying just "Malayalam" or "English" on the home screen does
**not** change it. To change it, open **Settings**, or say "change language to Malayalam".

## Home screen
Big talk button (tap to start, tap to stop) · **Your balance** card · **Recent payments** with status
(Successful, Failed, Cancelled, Expired) · quick bar: Balance, Recent, Send money, Help · on-screen **Yes / No**
and **1 2 3** buttons when Vaani asks a question · "Pay without speaking" (search, amount, PIN) · Settings.

## A payment, step by step
1. You say: "Priya-kku 412 roopa ayakkanam" (or "Send 412 rupees to Ashok Kumar").
2. Vaani finds the contact in a directory of 1,000 fictional people and shops. Similar names (three Priyas) trigger a
   question. Unknown contacts are refused. "I found Ashok Kumar in Kochi. The mobile number ends in 2233. Send money to this person?"
3. A **pending** payment is created. No balance changes yet.
4. Vaani reads the amount and asks for the PIN on a masked keypad. The PIN is never spoken and is stored only as a salted hash.
   Three wrong tries lock payments for 5 minutes.
5. The backend re-checks ownership, balance, limits and expiry, then debits and credits atomically with two ledger entries.
   A repeated request never debits twice. Only then does Vaani announce success and the new balance.
Limits: Rs 5,000 per payment, Rs 10,000 per day. Scam words (KYC, police, OTP, arrest, blocked) stop the flow.

## Speech: Whisper or browser
| | With `OPENAI_API_KEY` | Without a key |
|---|---|---|
| Vaani listens | Records in the browser, sends audio to the server, which calls OpenAI Whisper (`whisper-1`) with a hint prompt of banking words and Manglish. The key never reaches the browser. | Browser speech recognition (Chrome) |
| Vaani speaks | Device voice first; the server voice (`tts-1`) only when the device has no Malayalam voice | Device voice; if none for Malayalam, replies show on screen only, with a notice |
| Failure | A "key not set" or "service unavailable" notice, then automatic fallback to the browser | |
Whisper hears Malayalam script, English or Manglish. The rule-based understanding turns it into an action (balance, send,
history, status, find contact, help, language change). Unclear input is asked again, never guessed.
Voice recordings are sent to OpenAI only when a key is set, and Vaani does not store them.

## Settings (environment variables, see `.env.example`)
| Variable | Meaning | Default |
|---|---|---|
| `OPENAI_API_KEY` | Turns on Whisper and the server voice | empty (browser speech) |
| `VAANI_STT_MODEL` | Speech to text model | `whisper-1` |
| `VAANI_TTS_MODEL` / `VAANI_TTS_VOICE` | Server voice model and voice | `tts-1` / `nova` |
| `VAANI_ALLOW_RESET` | `1` allows `POST /api/reset`, which wipes all data (tests use it) | `0` |
| `VAANI_DB` | Database file | `/data/vaani.db` in Docker |
Model names can change over time (a third-party tracker reports OpenAI retiring `whisper-1` and `tts-1` in early 2027): change the variables, not the code.

## Tests
```bash
pip install -r requirements-dev.txt && python -m pytest -q      # 65 tests
```
They cover the 14 acceptance scenarios (sign-up, login, balance from the database, contact search, the Rs 412 transfer, both balances,
history, insufficient balance, wrong PIN and lockout, ambiguous recipient, cancellation, no double debit, manual fallback),
language preferences, any-number sign-up, amount parsing in English, Malayalam and Manglish, and the Whisper and voice endpoints (with a mocked OpenAI).

## Honest limits
- **Whisper and the server voice were tested with a mocked OpenAI, not a live key.** Check them with your own key before relying on them.
- Malayalam accuracy on real Kerala accents has not been measured. Understanding is rule-based, not a language model, so unusual phrasing can be missed.
- Malayalam spellings of names are matched from a fixed list. Malayalam wording in prompts should be reviewed by a native speaker.
- The bank, contacts and accounts are fictional. The OTP is a fixed demo code. SQLite, logins held in memory and one server process: not production security.
- Not built: real UPI, biometrics, real SMS or emergency calls, Supabase, a language model.
- Run `docker compose up` yourself once; I could not run Docker where this was built (the same steps were run in a clean Python environment instead).

## Files
`app.py` backend, conversation, ledger, Whisper and voice endpoints · `static/index.html` interface · `test_flow.py` tests ·
`Dockerfile`, `docker-compose.yml`, `.env.example`, `.dockerignore` · `requirements.txt`, `requirements-dev.txt`
