# Vaani: Say it, Pay it. Voice payments for elderly, rural and low-vision users (prototype)

Speak to check your balance, hear recent payments (with status), find a person or shop, and send money, in
**Malayalam, English or Manglish**. Vaani listens and answers aloud in the one language each user chooses at sign-up.
**Test money only. No real bank, no real SMS, no biometrics.**

**Live demo:** https://vaani-say-it-pay-it.vercel.app (open in Chrome, allow the microphone, use any 10-digit number and code `1234`).

**Hands-free:** tap **Begin** once (browsers need one tap before a page may speak). After that, every sign-up page is
answered by voice and moves on by itself, and at home you call Vaani by saying **"Hey Vaani"**, even in one breath:
"Hey Vaani, what is my balance?". Say "thank you" when you are done. Only the PIN is typed, never spoken.

## Start it (one command)

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) (Windows, macOS) or Docker Engine with the
Compose plugin (Linux). Then, in this folder:

```bash
docker compose up --build
```
Open **http://localhost:8000** in Chrome. It starts and shows the main screen **without a `.env` file and without any key**.
Stop it with `Ctrl+C` (or `docker compose down`). Demo data is kept in the `vaani-data` volume; `docker compose down -v` starts fresh.

To turn on Whisper (more accurate Malayalam speech recognition) and the server voice:
```bash
cp .env.example .env        # then put your key in OPENAI_API_KEY=
docker compose up --build
```
Without a key the home screen says "Voice recognition: browser" and Vaani uses the browser's own speech.
With a key it says "Voice recognition: Whisper".

## Set up on any device

| Where | How |
|---|---|
| **Windows / macOS / Linux with Docker** | `docker compose up --build`, then open http://localhost:8000 |
| **Windows without Docker** | Install Python 3.11+ from python.org (tick "Add python.exe to PATH"), then in PowerShell: `python -m venv .venv`, `.\.venv\Scripts\python -m pip install -r requirements.txt`, `.\.venv\Scripts\python -m uvicorn app:app --port 8000` |
| **macOS / Linux without Docker** | `python3 -m venv .venv`, `.venv/bin/python -m pip install -r requirements.txt`, `.venv/bin/python -m uvicorn app:app --port 8000` (Ubuntu/Debian: `sudo apt install python3-venv` first) |
| **Android phone or iPhone** | Use the live demo link, or run Vaani on a laptop and open it through an https tunnel (below). Phones only allow the microphone on `https://` links. |

**Phone through a tunnel (no account needed):** start Vaani on the laptop, then run
`cloudflared tunnel --url http://localhost:8000` and open the printed `https://….trycloudflare.com` link on the phone.
(Install: `winget install --id Cloudflare.cloudflared` on Windows, `brew install cloudflared` on macOS.)

### Which browser
| Device and browser | Talking to Vaani | Vaani speaking Malayalam |
|---|---|---|
| Android phone, **Chrome** (best) | English and Malayalam | Yes, natural Google voice (may need a one-time voice download) |
| Laptop, **Microsoft Edge** | Expected to work (not tested by voice) | Yes, natural Microsoft voice (Sobhana), picked automatically |
| Laptop, **Chrome** | Yes | No Malayalam voice: replies show in Malayalam and are spoken in English, with a tip to use Edge or Android |
| iPhone / iPad, Safari | May work with Siri & Dictation on (not tested) | Depends on iOS voices |
| Firefox | No speech recognition: use the typing box and buttons | English yes |

Everything also works without speaking: "Pay without speaking" (search, amount, PIN keypad), "Try phrases without a
microphone" (type what you would say) and the on-screen **Yes / No** and **1 2 3** buttons.

## How a new user signs up
Every page can be answered by voice or by tapping. When Vaani hears what a page needs, it fills it in, says it back and moves on.
1. Vaani greets in **English**. Say or type **any 10-digit mobile number** ("nine triple zero, triple zero, double zero one" works).
2. Say or type the demo code **1234** (clearly labelled TEST MODE; no SMS is sent).
3. Vaani reads out the **fictional bank accounts** made for that number. Say "the second one", "two" or "savings".
4. Say **your language** and, if you like, **the speed of Vaani's voice**, for example "Malayalam, slow". Vaani listens and
   replies in that language (both mixed: it listens for Manglish and replies in Malayalam). "Hear a sample" plays it at that speed.
   If the browser has no Malayalam voice, a note says so before you continue.
5. Say or confirm your name ("yes" or "no" is never taken as a name), optionally name an emergency contact and say their
   number (asked again if not all ten digits are heard; "skip" leaves it out), then create a 4-digit PIN on the keypad.
On this device the login is remembered for a day, so a returning user goes straight to the home screen.
To change the language later, open **Settings**, or say "change language to Malayalam".

## Home screen
Big talk button · **Your balance** card · **Recent payments** with status (Successful, Failed, Cancelled, Expired) ·
quick bar: Balance, Recent, Send money, Help · on-screen **Yes / No** and **1 2 3** buttons when Vaani asks a question ·
"Pay without speaking" · Settings (languages, voice speed, **how long Vaani waits after you stop talking**).

**"Hey Vaani":** after its greeting Vaani listens once; if nobody speaks, it waits quietly for "Hey Vaani" (the home
screen shows "Say “Hey Vaani” to start", with a 🎙 while it is listening). Say "Hey Vaani" and it answers "Yes, how can I help?",
or say the whole request in one breath. It also hears "Vaani", "Hi Vaani" and "ഹേ വാണി". "Thank you", "that's all", "nanni"
or "mathi" end the conversation and Vaani goes back to waiting (never in the middle of a payment). Settings → Hands-free
turns this off; then the big button starts each conversation.

Listening is built for slow speakers: Vaani keeps listening through short pauses, shows the words as they are heard,
starts listening only after it has finished speaking, and sends what you said after the chosen wait (or when you tap
the big button). Many ways of saying yes and no are understood, in English, Malayalam and Manglish.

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
Amounts can be digits, English words ("twelve hundred") or Malayalam/Manglish words ("ആയിരത്തി അഞ്ഞൂറ്", "aayirathi anjnooru").
If an amount is unclear, Vaani asks instead of guessing.

## Speech: Whisper or browser
| | With `OPENAI_API_KEY` | Without a key |
|---|---|---|
| Vaani listens | Records in the browser, sends audio to the server, which calls OpenAI Whisper (`whisper-1`) with a hint prompt of banking words and Manglish. The key never reaches the browser. | Browser speech recognition (Chrome) |
| Vaani speaks | Device voice first; the server voice (`tts-1`) only when the device has no Malayalam voice | Device voice (natural Malayalam in Edge and Android Chrome). With no Malayalam voice, the reply shows in Malayalam and its English twin is spoken, with a notice |
| Failure | A "key not set" or "service unavailable" notice, then automatic fallback to the browser | |
Voice recordings are sent to OpenAI only when a key is set, and Vaani does not store them.

## Settings (environment variables, see `.env.example`)
| Variable | Meaning | Default |
|---|---|---|
| `OPENAI_API_KEY` | Turns on Whisper and the server voice | empty (browser speech) |
| `VAANI_STT_MODEL` | Speech to text model | `whisper-1` |
| `VAANI_TTS_MODEL` / `VAANI_TTS_VOICE` | Server voice model and voice | `tts-1` / `nova` |
| `VAANI_ALLOW_RESET` | `1` allows `POST /api/reset`, which wipes all data (tests use it) | `0` |
| `VAANI_DB` | Database file | `/data/vaani.db` in Docker, `/tmp/vaani.db` on Vercel, `vaani.db` otherwise |
| `VAANI_SECRET` | Signs logins and the state each browser carries. Set the same long random value on every server copy (Vercel) | a new random value at each start (fine for Docker) |
Model names can change over time: change the variables, not the code.

## Deploy your own copy
- **Vercel:** add a `VAANI_SECRET` environment variable (any long random string), then run `npx vercel deploy --prod` in
  this folder (FastAPI is detected from `app.py`; no `vercel.json` needed). Vercel runs several server copies, each with its
  own memory and `/tmp` database, so a login is a signed token and each browser carries a signed copy of its own state
  (profile, balances, recent payments, where the conversation is). Any copy can continue the session. The PIN hash inside that
  copy is masked with the secret, so it cannot be guessed offline.
- **Any Docker host** (Render, Railway, a VM): build the `Dockerfile` and expose port 8000.

## Troubleshooting
| Problem | Fix |
|---|---|
| http://localhost:8000 does not load, but Docker says the container is running | Try **http://127.0.0.1:8000**. Some Windows PCs have another program on port 8000 for IPv6 `localhost`. |
| `port is already allocated` | Another program uses port 8000. Change `"8000:8000"` to `"8080:8000"` in `docker-compose.yml` and open http://localhost:8080. |
| Microphone not working | Click the icon left of the address bar → Microphone → Allow. On a phone, use an `https://` link. |
| Vaani speaks English while the screen shows Malayalam | The browser has no Malayalam voice (Chrome on a laptop). Open Vaani in Microsoft Edge, or Chrome on Android, for a natural Malayalam voice. |
| It hears me wrong | Check the "You said" line. In Settings, set "I will speak in" to the language you actually speak. Use the Yes / No buttons if needed. |
| It stops listening too early or waits too long | Settings → "Wait after I stop talking": Short / Normal / Long. You can also tap the big button when you finish. |
| "Please log in again" | The login expired (after 24 hours) or the server's `VAANI_SECRET` changed. Log in again with code `1234`; your account comes back. |
| "Hey Vaani" does nothing | Keep the Vaani page open and in front, and look for the 🎙 on the home screen. Check that Settings → Hands-free is on. Tapping the big button always works. |
| It says yes to the wrong person | It cannot: naming someone else while Vaani asks "Do you want to send money to this person?" starts a new recipient check. |

## Tests
```bash
pip install -r requirements-dev.txt && python -m pytest -q      # 78 tests
```
They cover the 14 acceptance scenarios (sign-up, login, balance from the database, contact search, the Rs 412 transfer, both balances,
history, insufficient balance, wrong PIN and lockout, ambiguous recipient, cancellation, no double debit, manual fallback),
language preferences, any-number sign-up, amount parsing in English, Malayalam and Manglish, yes/no understanding,
English words, names and numbers written in Malayalam script, the Whisper and voice endpoints (with a mocked OpenAI),
every step of sign-up and a payment landing on a fresh server copy (as on Vercel), including tampered state and forged logins,
"thank you" ending a conversation (but never a payment in progress), and the first-time welcome.
The hands-free sign-up and "Hey Vaani" were also run end to end in Chrome with a simulated microphone.

## Honest limits
- `docker compose up --build` was run and checked on Windows 11 with Docker Desktop (page, health check, a full payment, and
  15 users paying at the same time). The live Vercel link was checked with 12 users at a time and through the browser.
  Whisper and the server voice were tested with a mocked OpenAI, not a live key.
- "Hey Vaani" uses the browser's own speech recognition, so it works only while the Vaani page is open and in front, and
  only in browsers with speech recognition (Chrome, Edge). It has been tested with a simulated microphone, not yet with many real voices.
- Malayalam accuracy on real Kerala accents has not been measured. Understanding is rule-based, not a language model, so unusual phrasing can be missed.
- Malayalam spellings of names and cities are matched from a fixed list. Malayalam wording in prompts should be reviewed by a native speaker.
- The bank, contacts and accounts are fictional. The OTP is a fixed demo code. SQLite per server copy, with each browser
  carrying its own signed state: fine for a demo, not production security (that needs a shared database).
- Not built: real UPI, biometrics, real SMS or emergency calls, Supabase, a language model.

## Files
`app.py` backend, conversation, ledger, Whisper and voice endpoints · `static/index.html` interface · `test_flow.py` tests ·
`Dockerfile`, `docker-compose.yml`, `.env.example`, `.dockerignore` · `requirements.txt`, `requirements-dev.txt` · `.vercelignore`
