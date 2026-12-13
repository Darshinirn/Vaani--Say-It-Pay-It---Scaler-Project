# Vaani: Say it, Pay it. Voice payments for elderly, rural and low-vision users (prototype)

Speak to check your balance, hear recent payments (with status), find a person or shop, and send money, in
**Malayalam, Hindi, English, Manglish or Hinglish**. Vaani listens and answers aloud in the one language each user chooses at sign-up.
Pay a **mobile number** and hear the **name registered at the bank** first, as UPI apps show it; pay the people in
**your own phone contacts**; approve with your **fingerprint or face** (or the PIN).
**Test money only. No real bank, no real UPI money, no real SMS.**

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
Without a key the line at the bottom of the home screen says "Voice recognition: browser" and Vaani uses the browser's own speech.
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

### Install it as an app on the phone

Vaani installs like an app, with its own icon, opening full screen without the browser's address bar:

- **Android, Chrome:** open the live demo link, then tap **Install Vaani on this phone** under Begin (or Chrome's menu,
  **Add to Home screen**, then **Install**). Chrome builds a real Android app for it, which appears in the app drawer.
- **iPhone, Safari:** tap Share, then **Add to Home Screen**. (Safari's speech recognition is limited, so Android is better.)

The installed app is the same Vaani as the website and updates itself with each deploy. Payments, sign-in and voice
always go to the server; only the page and its icons are kept on the phone, so it can open without a network.

### Which browser
| Device and browser | Talking to Vaani | Vaani speaking Malayalam or Hindi |
|---|---|---|
| Android phone, **Chrome** (best) | English, Malayalam and Hindi | Yes, natural Google voice (may need a one-time voice download) |
| Laptop, **Microsoft Edge** | Expected to work (not tested by voice) | Yes, natural Microsoft voice (Sobhana), picked automatically |
| Laptop, **Chrome** | Yes | No Malayalam voice: replies show in Malayalam and are spoken in English, with a tip to use Edge or Android. Hindi uses Chrome's Google Hindi voice when the browser has it |
| iPhone / iPad, Safari | May work with Siri & Dictation on (not tested) | Depends on iOS voices |
| Firefox | No speech recognition: use the typing box and buttons | English yes |

Everything also works without speaking: "Pay without speaking" (search, amount, PIN keypad), "Try phrases without a
microphone" (type what you would say) and the on-screen **Yes / No** and **1 2 3** buttons.

## How a new user signs up
Every page can be answered by voice or by tapping. When Vaani hears what a page needs, it fills it in, says it back and moves on.
1. Vaani greets in **English**. Say or type **any 10-digit mobile number** ("nine triple zero, triple zero, double zero one" works).
2. Vaani says a one-time code has been sent to the mobile ending in its last four digits. In the demo no SMS goes out, and
   the page shows the code, **1234**. Say it or type it. (A real SMS provider plugs into `otp.py`; see [DEVELOPERS.md](DEVELOPERS.md).)
3. Vaani reads out the **fictional bank accounts** made for that number. Say "the second one", "two" or "savings".
4. Say **your language** and, if you like, **the speed of Vaani's voice**, for example "Hindi, slow". Vaani listens and
   replies in that language: Malayalam, Hindi or English, or a mix with English: **Manglish** (replies in Malayalam) or
   **Hinglish** (replies in Hindi). "Hear a sample" plays it at that speed.
   If the browser has no voice for that language, a note says so before you continue.
5. Say or confirm your name ("yes" or "no" is never taken as a name), optionally name an emergency contact and say their
   number (asked again if not all ten digits are heard; "skip" leaves it out), then create a 4-digit PIN on the keypad.
6. **Only my voice**: Vaani offers to learn your voice (three short sentences), so only you can wake her hands-free. "Skip"
   leaves it for Settings.
7. **People you pay**: pick them from your phone's contacts (Android Chrome), or say a name and then the number, or type
   them. A typed number shows its name and UPI ID on UPI before it is saved. Say "done" or "skip" to finish.
8. Where the phone or laptop has a fingerprint, face or Windows Hello check, Vaani offers it for approving payments.
On this device the login is remembered for a day, so a returning user goes straight to the home screen.
To change the language later, open **Settings**, or say "change language to Malayalam" or "Hindi mein baat karo".

## Home screen
Built around the conversation, in large type for low vision. The first screen is Vaani talking:
- **What Vaani says**, written large, with what she heard you say under it ("You said: …").
- **The thing she is talking about**, shown under her words while she says it:
  - the **person you are about to pay**: their name at the bank, mobile ending, UPI ID and the amount. If your phone
    contact says otherwise, a warning reads "Saved in your phone as Electricity Office, but at the bank this number belongs
    to Priya Nair";
  - your **balance card** (account, last four digits, your name and UPI ID);
  - your **last three payments**;
  - the **receipt** after every payment UPI answers: Paid, Declined by the bank, or Waiting for the bank, with the amount,
    who was paid (their name at the bank and UPI ID), the account it came from and the 12-digit UPI reference.
- **Yes / No** and **1 2 3** buttons when Vaani asks a question.
- **"You can say"**: phrases to try, in the chosen language (Manglish, or Hindi and Hinglish). Tapping one is the same as saying it.
- **A dock at the bottom**: the big **mic button** in the middle (it shows Listening, Thinking or Speaking), with Balance,
  Recent, Send and Help on either side. Send makes Vaani ask "Who should I send it to?". If Vaani has asked something,
  tapping the mic answers it; otherwise it starts a new conversation.

Below the first screen: **Recent payments** with status and UPI reference, **Pay again** (tap a person, then say the
amount), **My contacts**, "Pay without speaking" and "Try phrases without a microphone". **Settings** (top right):
languages, voice speed, **how long Vaani waits after you stop talking**, hands-free, fingerprint or face, and
**Clear all my data**: it deletes the sign-up, contacts, payment history, saved voice and fingerprint, and puts the test
money back where it started, after a confirmation. Use it to start a demo fresh.

Opening the app again starts a fresh conversation: a question left unanswered last time ("Do you want to send money to
Priya Nair?") is closed, so a "yes" to the greeting cannot confirm an old payment.

The digits Vaani reads aloud are the bold ones on screen: she says "reference ends in 0214" and the receipt shows
6310 4328 **0214**; the same goes for "account ending 5744" and "number ending 4321". The PIN keypad shows who you are
paying, how much, and from which account, above four boxes for the digits.

**"Hey Vaani":** after its greeting Vaani listens once; if nobody speaks, it waits quietly for "Hey Vaani" (the home
screen shows "Say “Hey Vaani” to start", with a green dot while it is listening). Say "Hey Vaani" and it answers "Yes, how can I help?",
or say the whole request in one breath. It also hears "Vaani", "Hi Vaani" and "ഹേ വാണി". "Thank you", "that's all", "nanni"
or "mathi" end the conversation and Vaani goes back to waiting (never in the middle of a payment). Settings → Hands-free
turns this off; then the big button starts each conversation.

Listening is built for slow speakers: Vaani keeps listening through short pauses, shows the words as they are heard,
starts listening only after it has finished speaking, and sends what you said after the chosen wait (or when you tap
the big button). Many ways of saying yes and no are understood, in English, Malayalam, Manglish, Hindi and Hinglish ("haan", "हां", "nahi ji").

## A payment, step by step
1. You say: "Priya-kku 412 roopa ayakkanam" (or "Send 412 rupees to Ashok Kumar").
2. Vaani looks in **your phone contacts** first, then in a directory of 1,000 fictional people and shops. Similar names
   (three Priyas) trigger a question. Unknown names are refused. "I found Ashok Kumar in Kochi. The mobile number ends in 2233.
   Send money to this person?" A mobile number is looked up on UPI (below).
3. A **pending** payment is created. No balance changes yet.
4. Vaani reads the amount and asks for your **fingerprint or face** (if turned on) or the **PIN** on a masked keypad. The PIN
   is never spoken and is stored only as a salted hash. Three wrong tries lock payments for 5 minutes.
5. The backend re-checks ownership, balance, limits and expiry, then asks the **UPI rail** to move the money and records its
   answer: on success, a debit and a credit in one transaction (two ledger entries) with the **12-digit UPI reference number**.
   A repeated request never debits twice; a payment the bank has not answered yet is asked about, never sent again.
   Only then does Vaani announce success, the last four digits of the reference, and the new balance.
Limits: Rs 5,000 per payment, Rs 10,000 per day.

**Scams stop everything.** Vaani listens for the three kinds of UPI fraud that elderly people are most often talked into, in
English, Hinglish, Manglish, Hindi and Malayalam. It cancels any payment waiting for a PIN, says why it is a fraud, and gives
the cyber crime helpline, 1930:

| Kind | What the person might say | What Vaani explains |
|---|---|---|
| Fake police | "CBI said I am under digital arrest", "courier mein drugs mile", "പോലീസ് വിളിച്ചു" | Police, CBI and customs never ask for money on a call; there is no digital arrest |
| Prize or refund | "I won a lottery", "PIN daalo, refund milega", "ലോട്ടറി അടിച്ചു", "double your money", task jobs | You never need a PIN or a payment to receive money |
| Fake bank | "KYC block ho gaya", "OTP", "Aadhaar link karo", "बिजली कट जाएगी", "install AnyDesk" | Banks never ask for KYC, an OTP or a PIN on a call, or for an app to be installed |

Everyday payments are left alone: gifts, electricity bills, insurance premiums and the name Jeet do not set it off.
Amounts can be digits, English words ("twelve hundred") Malayalam/Manglish words ("ആയിരത്തി അഞ്ഞൂറ്", "aayirathi anjnooru")
or Hindi/Hinglish words ("पांच सौ", "paanch sau", "ढाई सौ" = 250, "डेढ़ हज़ार" = 1500). "bhej do" and "ek baar" are not read as amounts.
If an amount is unclear, Vaani asks instead of guessing.

## Pay a mobile number: hear the name at the bank first (UPI)
Say **"Send 500 rupees to 98476 54321"** (any grouping, "+91 98476-54321", or "nine eight four seven …"). Before anything
is prepared, Vaani asks UPI who owns the number and reads the **bank-registered name**:
"Number ending 4321 is on UPI as Priya Nair, Kochi. Do you want to send money to Priya Nair?"
- **Your phone contacts are checked too.** If you saved a number as "Electricity Office" but it belongs to someone else,
  Vaani says: "Please check. In your phone contacts, number ending 4321 is saved as Electricity Office, but on UPI it is
  registered to Priya Nair." That is the moment a scam usually slips through.
- **A name that is not in your contacts**: "Send 500 to Ramesh" makes Vaani ask for Ramesh's mobile number. She looks it
  up on UPI, reads out the name registered at the bank, and shows the UPI ID and bank on screen before anything is
  prepared. If the bank's name is someone else's, she says so: "Please check. You asked for Ramesh, but number ending 4321
  is registered on UPI to Priya Nair." "Cancel" or "no" stops it.
- **A new number** is saved as a UPI payee after the lookup, so next time you can say the name.
- **Typing a number** in My contacts → "Add a contact by hand" shows "✓ On UPI: Priya Nair" before you save.
- Every successful payment gets a **12-digit UPI reference number** (said: the last four digits; shown in Recent payments).

**Sandbox test numbers** (like a payment gateway's test mode): `6000000001` always succeeds, `6000000002` is declined by
the receiving bank (nothing moves), `6000000003` is not confirmed at first ("Waiting for the bank"); saying "check payment
status" settles it, once. The 1,000 directory people and shops have registered names. Any other number has a test account
with no registered name: Vaani will not pay a number it cannot name, except one you saved in your own contacts.

### How UPI plugs in (`upi.py`)
The app talks to banks only through two interfaces, and each method is one NPCI API. `PayerBank` is the user's own bank:
`accounts(mobile)` (ReqListAccount) and `balance(...)` (ReqBalEnq). `UPIRail` is the switch: `resolve(number or UPI ID)` →
name at the bank (ReqValAdd), `pay(order)` → SUCCESS / FAILED / PENDING with the reference (ReqPay), `status(id)` → the final
answer (ReqChkTxn). Two flags say what a real bank does itself: it holds the money (`money_in_vaani = False`) and checks the
UPI PIN (`pin_at_bank = True`). [DEVELOPERS.md](DEVELOPERS.md) lists what else a real bank needs (NPCI's PIN screen in a
native app, device binding). A payment is **authorised** (PIN or fingerprint, every check, marked
"processing"), then **sent** through the rail, then **settled** in the ledger from the rail's answer. If the rail gives no
clear answer, the payment waits and is asked about later: it is never sent twice.

| `VAANI_UPI_RAIL` | Rail | Status |
|---|---|---|
| `sandbox` (default) | `SandboxUPI`: Vaani's own UPI switch for test money, no keys, works offline | Used by the demo; tested |
| `cashfree` | `CashfreeUPI`: [Cashfree Payouts](https://www.cashfree.com/docs/api-reference/payouts/v2) sandbox: name lookup by phone or UPI ID (`validatePayout`), UPI payout, status with the UTR | Written from Cashfree's documentation and tested against a mocked Cashfree; **not yet run against the live sandbox** (needs your test keys, and Cashfree must turn on UPI payouts and validation for the account, even in the sandbox) |
| `npci` | `NPCIUPI`: where a sponsor-bank (PSP) integration with NPCI goes | Skeleton: each method names its NPCI API |

To show a typed number's **actual** UPI ID and bank-registered name while the money stays test money, keep the sandbox
rail and set `VAANI_UPI_LOOKUP=cashfree` with Cashfree keys (`upi.LookupSandbox`). Real people's UPI IDs need Cashfree
production keys; the sandbox only knows Cashfree's test payees. See [DEVELOPERS.md](DEVELOPERS.md#real-upi-ids-with-test-money).

There is no public NPCI sandbox: UPI access goes through a sponsor bank or a payment company. Plugging one in is one
class implementing both interfaces (five methods); the conversation, the page and the ledger do not change. With real money, the payer
also types their **UPI PIN** in NPCI's own secure screen; Vaani's voice confirmation and fingerprint stay as the app's own
check before it. If a rail cannot start (for example, missing keys), Vaani falls back to the sandbox and the line at the bottom of the home screen says
which one is in use ("Payments: Vaani UPI sandbox").

## Your phone contacts
**My contacts** on the home screen: on an **Android phone in Chrome**, "Add from phone contacts" opens the phone's own
contact picker. You choose who; Vaani keeps only the name and one mobile number (up to 50); a website can never read the
whole address book. Other browsers (iPhone, laptops) show "Add a contact by hand". When you name someone, Vaani looks in your
contacts first, in English, Malayalam or Hindi script ("അമ്മ" finds "Amma", "Priya-kku" finds "Priya Chechi", "प्रिया नायर को" finds Priya Nair). Saying "add contact"
points to the button. "Forget my phone contacts" removes them (payment history stays).

## Fingerprint or face
Right after you make your PIN, on a phone or laptop with a fingerprint, face or Windows Hello lock, Vaani asks whether to
use it ("yes" by voice or a tap). From then on, a payment asks the phone to check your fingerprint or face; the phone signs a
one-time challenge for that one payment (a passkey, WebAuthn), and the server checks the signature, the website, the
challenge and a counter that catches copied keys. **Vaani never sees a fingerprint or a face.** If the check fails or is
cancelled, the PIN keypad opens. Settings → "Fingerprint or face" turns it on or off. It needs an `https://` link or
`http://localhost` (browsers refuse passkeys on `127.0.0.1`).

## Only my voice
So that a TV or someone nearby cannot start Vaani, it can learn the owner's voice. Vaani offers this at sign-up; later, in **Settings → Only my voice**, tap
"Teach Vaani my voice" and say three short sentences after Vaani ("Hey Vaani, what is my balance?" and two more, in your
language). **Cancel** stops it at any time, and if one sentence comes out wrong (a cough, a noise), Vaani asks for just that
one again. From then on, hands-free answers only that voice: another voice saying "Hey Vaani" gets "Sorry, I answer only
Lakshmi's voice. Lakshmi can tap the big button to talk" (said aloud at most once a minute, then only shown). "Test my voice"
says whether a sentence sounds like you and shows the match. "Turn off and forget my voice" deletes it.
- **What is checked.** On a laptop (Chrome, Edge) the voice that said "Hey Vaani" is checked while the browser recognises the
  words. On Android, Chrome's recogniser keeps the microphone to itself, so the request after "Hey Vaani" is recorded and
  checked before it is sent to Whisper. That needs `OPENAI_API_KEY`. Without it, hands-free pauses on Android while the
  voice check is on, and Settings says so.
- **What is not checked.** Once your voice starts a conversation, Vaani follows it until it ends. A tap on the big button,
  or any button, always works. Every payment still needs the PIN or fingerprint, because a recording of your voice could pass a voice check.
- **Private.** The check runs in the browser: the WeSpeaker ResNet34 model (VoxCeleb, CC BY 4.0) on ONNX Runtime Web
  (MIT), both in `static/voice/` with their notices. The voiceprint, 256 numbers, stays in this browser on this device.
  No audio is sent anywhere for the check. About 41 MB downloads once, the first time the check is used. A check takes about
  0.2 s on a laptop.
- **How sure.** A new sentence is compared with the taught voice (cosine similarity). It needs 40 to 50%, set from how steady
  your voice was while teaching. In tests with synthetic voices, the taught voice scored 68 to 94% and other voices 7 to 36%.

## Speech: Whisper or browser
| | With `OPENAI_API_KEY` | Without a key |
|---|---|---|
| Vaani listens | Records in the browser, sends audio to the server, which calls OpenAI Whisper (`whisper-1`) with a hint prompt of banking words and Manglish (Hindi for Hindi and Hinglish speakers, so their words come back in Devanagari). The key never reaches the browser. | Browser speech recognition (Chrome) |
| Vaani speaks | Device voice first; the server voice (`tts-1`) only when the device has no Malayalam or Hindi voice | Device voice (natural Malayalam in Edge and Android Chrome). With no voice for the language, the reply shows in Malayalam or Hindi and its English twin is spoken, with a notice |
| Failure | A "key not set" or "service unavailable" notice, then automatic fallback to the browser | |
Voice recordings are sent to OpenAI only when a key is set, and Vaani does not store them.

## Settings (environment variables, see `.env.example`)
| Variable | Meaning | Default |
|---|---|---|
| `OPENAI_API_KEY` | Turns on Whisper and the server voice | empty (browser speech) |
| `VAANI_STT_MODEL` | Speech to text model | `whisper-1` |
| `ANTHROPIC_API_KEY` | Claude helps when Vaani does not understand a sentence, and stops payment requests that tell a fraud story. A key pasted in Settings -> Claude on the phone is used instead when there is one | empty (Vaani's own rules only) |
| `VAANI_CLAUDE_MODEL` / `VAANI_CLAUDE_TIMEOUT` | Claude model, and how long a voice turn waits for it (seconds) | `claude-opus-5-5` / `8` |
| `VAANI_TTS_MODEL` / `VAANI_TTS_VOICE` | Server voice model and voice | `tts-1` / `nova` |
| `VAANI_ALLOW_RESET` | `1` allows `POST /api/reset`, which wipes all data (tests use it) | `0` |
| `VAANI_DB` | Database file | `/data/vaani.db` in Docker, `/tmp/vaani.db` on Vercel, `vaani.db` otherwise |
| `VAANI_SECRET` | Signs logins and the state each browser carries. Set the same long random value on every server copy (Vercel) | a new random value at each start (fine for Docker) |
| `VAANI_UPI_RAIL` | Which UPI rail moves the test money: `sandbox` or `cashfree` | `sandbox` |
| `VAANI_UPI_LOOKUP` | `cashfree`: look payees up on real UPI (their actual UPI ID and bank name) while payments stay test money | empty |
| `VAANI_UPI_PEOPLE` | Payees whose real UPI ID and bank name Vaani shows without a lookup provider, one per line or separated by `;`: `mobile, name at the bank, UPI ID, bank`. Keep it in the host's settings, never in the code. Payments to them stay test money | empty |
| `CASHFREE_CLIENT_ID` / `CASHFREE_CLIENT_SECRET` | Cashfree Payouts keys, for `VAANI_UPI_RAIL=cashfree` or `VAANI_UPI_LOOKUP=cashfree` | empty |
| `CASHFREE_BASE_URL` | Cashfree Payouts host | `https://sandbox.cashfree.com/payout` |
| `VAANI_OTP` | Sign-in codes: `demo` (no SMS, the code 1234 is shown) or `sms` (once an SMS provider is written into `otp.py`) | `demo` |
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
| Vaani speaks English while the screen shows Malayalam or Hindi | The browser has no voice for that language (for Malayalam: Chrome on a laptop). Open Vaani in Microsoft Edge, or Chrome on Android, for a natural Malayalam voice. |
| It hears me wrong | Check the "You said" line. In Settings, set "Your language" to the language you actually speak (Hinglish if you mix Hindi and English). Use the Yes / No buttons if needed. |
| It stops listening too early or waits too long | Settings → "Wait after I stop talking": Short / Normal / Long. You can also tap the big button when you finish. |
| "Please log in again" | The login expired (after 24 hours) or the server's `VAANI_SECRET` changed. Log in again with code `1234`; your account comes back. |
| "Hey Vaani" does nothing | Keep the Vaani page open and in front, and look for the green dot next to "Say “Hey Vaani” to start" at the top of the conversation. Check that Settings → Hands-free is on. Tapping the big button always works. |
| It says yes to the wrong person | It cannot: naming someone else while Vaani asks "Do you want to send money to this person?" starts a new recipient check. |
| No "Add from phone contacts" button | The phone's contact picker exists only in Chrome on Android. Elsewhere, use "Add a contact by hand". |
| Vaani never offers fingerprint or face | The device has no fingerprint, face or Windows Hello lock set up, or the page is open on `http://127.0.0.1`: use `http://localhost:8000` or an `https://` link. |
| "Payments: Vaani UPI sandbox" although `VAANI_UPI_RAIL=cashfree` | The Cashfree keys are missing, so Vaani fell back to the sandbox. Set `CASHFREE_CLIENT_ID` and `CASHFREE_CLIENT_SECRET`, then run `python upi.py check success@upi`. |

## Tests
```bash
pip install -r requirements-dev.txt && python -m pytest -q      # 134 tests
```
They cover the 14 acceptance scenarios (sign-up, login, balance from the database, contact search, the Rs 412 transfer, both balances,
history, insufficient balance, wrong PIN and lockout, ambiguous recipient, cancellation, no double debit, manual fallback),
language preferences, any-number sign-up, amount parsing in English, Malayalam, Manglish, Hindi and Hinglish, yes/no understanding,
English words, names and numbers written in Malayalam or Devanagari script, choosing Hindi by voice or in Settings, the Whisper and voice endpoints (with a mocked OpenAI),
every step of sign-up and a payment landing on a fresh server copy (as on Vercel), including tampered state and forged logins,
"thank you" ending a conversation (but never a payment in progress), the first-time welcome, and the voice check's files being served with the types browsers need.
Phone contacts (found first, in both scripts, private to their owner, forgotten on request), fingerprint approval with a
software passkey that signs like a phone (and every forged, replayed or copied signature refused), and UPI: paying a spoken
number after hearing the name at the bank, the warning when a saved name differs, declined and late bank answers (never paid
twice), a name not in the contacts answered with its number (and the bank's name checked against the name said), any rail
plugged in by subclassing, a stand-in real bank (it keeps the money and checks the UPI PIN) plugged in through both interfaces,
the sign-in code sender swapped for a stand-in SMS provider, the Cashfree adapter against a mocked Cashfree, and older databases upgraded in place.
The hands-free sign-up, "Hey Vaani", phone contacts (with a simulated contact picker), fingerprint approval (with a
simulated authenticator) and the UPI flows were also run end to end in Chrome with a simulated microphone.
"Only my voice" was run in Chrome with a simulated microphone playing synthetic voices: teaching, "Test my voice", the
"Hey Vaani" check on a laptop, and the recorded-request check used on Android. The owner's voice was let in each time and the others refused.

## Honest limits
- `docker compose up --build` was run and checked on Windows 11 with Docker Desktop (page, health check, a full payment, and
  15 users paying at the same time). The live Vercel link was checked with 12 users at a time and through the browser.
  Whisper and the server voice were tested with a mocked OpenAI, not a live key.
- "Hey Vaani" uses the browser's own speech recognition, so it works only while the Vaani page is open and in front, and
  only in browsers with speech recognition (Chrome, Edge). It has been tested with a simulated microphone, not yet with many real voices.
- Malayalam and Hindi accuracy on real accents has not been measured. Understanding is rule-based, not a language model, so unusual phrasing can be missed.
- Malayalam and Hindi spellings of names and cities are matched from a fixed list. Malayalam and Hindi wording in prompts should be reviewed by native speakers.
- Hindi and Hinglish were tested by typing (and in Chrome with Hindi text), not yet with real Hindi speech.
- The bank, contacts and accounts are fictional. The OTP is a fixed demo code. SQLite per server copy, with each browser
  carrying its own signed state: fine for a demo, not production security (that needs a shared database).
- UPI is a sandbox: the names it returns are the fictional directory's, and reference numbers are generated. The Cashfree
  adapter has not been run against Cashfree's live sandbox yet. Real money needs a sponsor bank (no public NPCI sandbox exists).
- The phone contact picker works only in Chrome on Android. Fingerprint or face was tested with a simulated authenticator
  in the browser and in the tests, not yet on many real phones.
- "Only my voice" has been tested only with synthetic voices, not yet with real people, accents, colds, noisy rooms, or
  on Android phones. The match threshold may need tuning with real voices. A voice check can be fooled by a recording, so
  it only decides who may start Vaani hands-free; payments always need the PIN or fingerprint.
- Not built: real UPI money, real SMS or emergency calls, Supabase, a language model.

## Files
`DEVELOPERS.md` developer guide (stack, how the voice works, plugging in NPCI and SMS) · `app.py` backend, conversation,
ledger, passkeys, Whisper and voice endpoints · `upi.py` bank and UPI interfaces (sandbox, Cashfree, NPCI skeleton) ·
`otp.py` sign-in code interface (demo code, SMS skeleton) · `static/index.html` interface · `static/voice/` on-device voice check (`voiceid.js`, model, runtime, `NOTICE.txt`) · `test_flow.py` tests ·
`Dockerfile`, `docker-compose.yml`, `.env.example`, `.dockerignore` · `requirements.txt`, `requirements-dev.txt` · `.vercelignore`
