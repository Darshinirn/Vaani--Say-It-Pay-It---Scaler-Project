# Vaani developer guide

Vaani is a voice-first UPI payment app for older, rural and low-vision people. You talk to it in Malayalam, Hindi,
English, Manglish or Hinglish: "Hey Vaani, Priya ko 500 rupaye bhejo". Before any money moves, Vaani reads out the name
registered at the bank, and a PIN or fingerprint approves the payment.

This is a prototype with **test money**. Everything that would touch a real bank or SMS sits behind an interface with a
working stand-in, so a real provider is one class:

| Real-world part | Interface | Stand-in used today | Real implementation |
|---|---|---|---|
| The payer's bank: accounts, balance | `upi.PayerBank` | `TestBank` in `app.py` (accounts in SQLite) | `upi.NPCIUPI` (skeleton) |
| The UPI switch: payee name, payment, status | `upi.UPIRail` | `upi.SandboxUPI` | `upi.NPCIUPI` (skeleton), `upi.CashfreeUPI` |
| Sign-in code by SMS | `otp.OtpSender` | `otp.DemoOtp` (code 1234 on screen) | `otp.SmsOtp` (skeleton) |

Live demo: https://vaani-say-it-pay-it.vercel.app

## Languages and stack

| Part | Language | What it uses |
|---|---|---|
| Server | Python 3.11+ | FastAPI, Pydantic, SQLite (standard library), httpx (Cashfree, OpenAI), cryptography (fingerprint signatures) |
| Page | JavaScript, HTML, CSS | One file, `static/index.html`: no framework, no build step. Web Speech API (listening and speaking), Web Audio and AudioWorklet (recording), WebAuthn (fingerprint or face), Contact Picker API (phone contacts) |
| Voice check | JavaScript, plus an ONNX model | `static/voice/voiceid.js`, ONNX Runtime Web 1.31 (WebAssembly), WeSpeaker ResNet34 speaker model |
| Tests | Python | pytest with FastAPI's TestClient: 134 tests in `test_flow.py` |

**Spoken languages.** A user has two settings:
- `lang`: the language Vaani replies in. One of `en`, `ml` (Malayalam) or `hi` (Hindi).
- `speak`: the language they speak. One of `en`, `ml`, `hi` or `mixed`.

Manglish is `speak=mixed` with `lang=ml`, and Hinglish is `speak=mixed` with `lang=hi`. Every reply exists in all three
reply languages. Understanding takes Malayalam script, Devanagari and the same words typed in Latin letters.

Python dependencies are in `requirements.txt`; the tests also need `requirements-dev.txt`. Nothing else is installed:
the speaker model and its runtime are files in `static/voice/`.

## Run, test, deploy

```bash
pip install -r requirements-dev.txt
python -m uvicorn app:app --port 8000        # http://localhost:8000
python -m pytest -q                          # 134 tests, about 30 s
docker compose up                            # or one container, port 8000
vercel deploy --prod                         # Vercel: set VAANI_SECRET first (below)
```

Environment variables are listed in `.env.example` and in the README. The ones that choose a provider:
`VAANI_UPI_RAIL` (`sandbox`, `cashfree`, `npci`), `VAANI_UPI_LOOKUP` (`cashfree`: real UPI IDs with test money),
`VAANI_OTP` (`demo`, `sms`) and `OPENAI_API_KEY` (Whisper).

## Code map

| File | What is in it |
|---|---|
| `app.py` | Every API endpoint, the conversation, the payment engine and ledger, contacts, fingerprint (passkeys), Whisper and voice endpoints, and the state each browser carries |
| `upi.py` | `PayerBank` and `UPIRail` interfaces, plus `SandboxUPI`, `CashfreeUPI` and `NPCIUPI` |
| `otp.py` | `OtpSender` interface, plus `DemoOtp` and `SmsOtp` |
| `static/index.html` | The whole page: sign-up, home, listening and speaking, "Hey Vaani", settings, the voice check's interface |
| `static/manifest.webmanifest`, `static/sw.js`, `static/icons/` | Installing Vaani as a phone app (below) |
| `static/voice/` | On-device voice check: `voiceid.js`, the model (`wespeaker-resnet34-LM.onnx`), ONNX Runtime Web, `NOTICE.txt` with licences |
| `test_flow.py` | Tests |

`app.py` is in this order: database and seed data, carried state, replies (`M`, `HI`), word lists, understanding (amounts
and names), UPI lookups, payment engine, conversation (`step`), passkeys, endpoints, speech endpoints.

## How a voice request flows

```
"Hey Vaani"              the browser's recogniser listens for the wake word (WAKE_RE), in the user's language
  → voice check          only when "Only my voice" is on (below)
  → listen               browser recognition, or a recording sent to /api/stt (Whisper) when OPENAI_API_KEY is set
  → POST /api/turn       the words, and how sure the recogniser was
  → step()               rule-based understanding and a small state machine (no LLM)
  → reply                text in the user's language, its English twin, and what to show (balance, payee, receipt)
  → speak                the device's voice; the server voice (/api/tts) only when the device has none for the language
  → listen again         while Vaani is waiting for an answer, otherwise back to waiting for "Hey Vaani"
```

### Listening

- **Browser recognition** (default) uses `SpeechRecognition` with `hi-IN` for Hindi and Hinglish, `ml-IN` for Malayalam and
  Manglish, and `en-IN` for English (`recLang()`). Chrome and Edge support it; Firefox does not.
- **Whisper** (`/api/stt`): when `OPENAI_API_KEY` is set, the page records the request and the server sends it to OpenAI
  with a hint prompt of banking words and names. The key never reaches the browser.
- **Claude** (`claude_ai.py`, optional): Claude cannot hear audio, so it works on the recognised words. When Vaani's own
  rules do not understand a sentence, `claude_retry()` asks Claude what was meant and Vaani answers as if the plain
  command ("send 412 rupees to Ashok Kumar") had been said, so the read-back, limits and PIN all still apply. A payment
  request that tells a story (who called, why it is urgent) is also checked for fraud; a match stops it with the
  `scam_*` reply. Claude only fills in a fixed form (structured output) and never moves money. The key is
  `ANTHROPIC_API_KEY` on the server, or one pasted in Settings -> Claude, kept in the phone's storage and sent as
  `x-claude-key` only with `/api/turn` and `/api/claude/check`; it is never stored on the server. Without a key, or
  when Claude does not answer within `VAANI_CLAUDE_TIMEOUT` seconds, Vaani answers as before. Tests: `test_claude.py`.
- Numbers are spoken in many ways ("nine double eight", "98476 54321", Malayalam and Hindi number words). `digits()` in the
  page and `join_numbers()`, `amount()`, `ml_amount()` and `hi_amount()` on the server turn them into digits.

### Understanding (`step()` in `app.py`)

The text is normalised first. Malayalam and Devanagari spellings that can be typed two ways become one form, and names
are compared by a phonetic key (`pkey`), so "Priya", "പ്രിയ" and "प्रिया" match. Then word lists decide the intent: balance,
send, history, status, help, cancel, a language change, or scam words (`SCAM_KINDS`: fake police, prize or refund, fake bank; each has its own warning). Scam words stop everything
and give a warning.

The conversation is a small state machine. Its state is kept per user and travels with each request (see "State on Vercel"):

| State | Vaani is waiting for |
|---|---|
| `IDLE` | a new request |
| `ASK_PAYEE` | who to pay ("Send money" alone) |
| `ASK_NUMBER` | the mobile number of someone not in the contacts |
| `PICK` / `NARROW` | which of 2–3 matching people, or more detail when there are many |
| `VERIFY` | yes or no to the payee, after hearing the name registered at the bank |
| `ASK_AMOUNT` | how much |
| `PIN` | the PIN or fingerprint (never taken by voice) |
| `HELP_CONFIRM` | yes or no to calling the emergency contact |

**A name that is not in the contacts.** "Send 500 to Ramesh" with no Ramesh among the user's contacts or the directory
moves to `ASK_NUMBER`. Vaani asks for Ramesh's number, looks it up on UPI and reads out the name registered at the bank.
If the bank's name is not Ramesh, Vaani says so: "Please check. You asked for Ramesh, but number ending 4321 is registered on
UPI to Priya Nair." The page shows the payee's UPI ID and bank before anything is prepared. A number already saved in the
contacts keeps its saved name.

### Speaking

The page picks the device's voice for the reply language (`pickVoice`). Edge and Android Chrome have natural Malayalam and
Hindi voices. If the device has none, the reply is shown in Malayalam or Hindi and its English twin is spoken, or, with
`OPENAI_API_KEY`, the server voice is used. Vaani stops listening while she speaks, so she never hears herself.

### Only my voice (speaker check, on the device)

An optional check so that a TV or another person cannot start Vaani hands-free. It is offered once at sign-up (step 7)
and later in Settings.

1. **Teaching.** The user says three short sentences in their language. Vaani says each one, waits until she is quiet
   (plus 0.4 s, so her own voice never goes into the recording), then records until the speaker pauses. "A sound" means
   clearly louder than the room, measured in the first 0.4 s of each recording, not a fixed level. Each recording needs at
   least 0.8 s of speech (three tries; a microphone giving pure silence, usually because another app holds it, gets its own
   message). Each one becomes a 256-number voiceprint (an "embedding"), and the three are averaged into one. If one sounds
   unlike the other two (similarity under 0.4), only that sentence is asked for again, up to twice. Cancel, closing
   Settings or leaving the page stops teaching at once and changes nothing. No speech recognition runs while a voice is
   being taught: on Android it would hold the microphone. The voiceprint is stored in this browser only (`localStorage`),
   under the user's mobile number. No audio leaves the device.
2. **Features.** `voiceid.js` resamples to 16 kHz, trims silence (energy-based), then computes 80 Kaldi-style log mel filterbank
   features: 25 ms frames every 10 ms, Hamming window, pre-emphasis 0.97, then mean normalisation.
3. **Model.** WeSpeaker ResNet34 (trained on VoxCeleb, CC BY 4.0) runs in ONNX Runtime Web (WebAssembly, one thread). About
   0.2 s per check on a laptop. The files, about 41 MB, download the first time the check is used.
4. **Checking.** A new recording is compared with the voiceprint by cosine similarity. It needs 0.40 to 0.50, set from how
   steady the voice was while teaching (default 0.45). At least 0.35 s of speech is needed to judge, and a lone "Hey Vaani" is
   about 0.45 s. If it is too short, Vaani asks for a little more.
5. **When it runs.** On a laptop, the page records in parallel with the browser's recogniser and checks the voice that said
   "Hey Vaani". On Android, Chrome's recogniser keeps the microphone to itself, so the request is recorded instead, checked,
   and then sent to Whisper. That needs `OPENAI_API_KEY`; without it, hands-free pauses on Android while the check is on.
6. **What it is not.** It does not approve payments. A recording of someone's voice could pass it, so every payment still
   needs the PIN or fingerprint. A tap on the big button always works.

In tests with synthetic voices, the taught voice scored 0.68–0.94 and other voices 0.07–0.36. It has not yet been measured
on many real voices and phones.

### Sign-up by voice

Each sign-up page asks its question aloud and listens (`hearStep`, `askHear`); typing and tapping also work on every page.

1. Mobile number.
2. One-time code (the demo shows the code).
3. Choose an account.
4. Language and voice speed.
5. Name and an optional emergency contact.
6. PIN. Skipped when the bank checks its own UPI PIN.
7. "Only my voice" (can be skipped).
8. People you pay: pick them from the phone (Android Chrome's contact picker), say a name and number, or type them. A typed
   number shows its name and UPI ID on UPI before it is saved.
9. Fingerprint or face, offered only where the device supports it.

## Starting fresh

Settings → "Clear all my data" calls `POST /api/profile/clear`. `forget(mobile)` deletes the sign-up, its payments and
ledger entries, phone contacts, fingerprint keys, audit entries and saved state, and puts the test balances back
(`starting_balances`). The page then removes every `vaani*` key from the phone's storage.

On hosts like Vercel another server copy may still hold the old data. So the answer carries a signed "cleared" note
(`cleared_marker`), which the phone keeps as its carried state and sends with each request. `_import_state` then forgets
any sign-up for that number made before the note's time. A sign-up made after it is the fresh start and is kept, and the
next sign-up replaces the note. A note with a bad signature is ignored.

## Installing as a phone app

Vaani is a web app that phones can install (a progressive web app). Chrome on Android turns it into a real Android app
(a WebAPK) with its own icon in the app drawer, opening full screen. Three pieces make that work:

- `static/manifest.webmanifest`, served at `/manifest.webmanifest`: the name, icons (including a maskable one for
  Android's round icons), colours, `display: standalone` and two screenshots for Chrome's install sheet.
- `static/sw.js`, served at `/sw.js` with `Cache-Control: no-cache` so the root scope covers the whole site. Pages are
  network first, so each deploy shows at once; the last copy of the page and the icons are kept for starting offline.
  `/api/...` (money, sign-in, voice) is never cached.
- The page keeps Chrome's `beforeinstallprompt` and shows **Install Vaani on this phone** under Begin only when Chrome
  offers it, and never inside the installed app.

Everything else is unchanged inside the app: Chrome's speech recognition, voices, passkeys and the contact picker all
work, because the installed app runs in Chrome. The icons are the logo mark; to change them, replace the PNGs in
`static/icons/` at the same sizes.

**A Play Store app** would wrap the same site in a Trusted Web Activity (Bubblewrap or PWABuilder build the APK and need
`/.well-known/assetlinks.json` on the site). A bank's native app is needed for NPCI's PIN screen in any case (below).

## Payments

A payment has three steps, so it can never be sent twice:

1. **Prepare** (`prepare_transfer`): checks the account, the amount, the limits (₹5,000 per payment, ₹10,000 per day) and the
   balance. It creates a `pending` payment that expires in 5 minutes.
2. **Authorise** (`authorize`): checks the PIN (3 wrong tries lock it for 5 minutes) or a fingerprint signature, checks
   everything again, and marks the payment `processing`.
3. **Send and settle** (`RAIL.pay`, then `settle`): the rail answers SUCCESS, FAILED or PENDING.
   - **SUCCESS** records the payment with its UPI reference. With test money, the ledger also moves the balances (double
     entry, in one transaction).
   - **FAILED** moves nothing.
   - **PENDING**, or no answer at all, leaves the payment `processing`. Later it is asked about with `RAIL.status`, never
     sent again.

**Fingerprint or face** uses passkeys (WebAuthn). The phone checks the fingerprint and signs a one-time challenge for that
payment; Vaani keeps only the public key and checks the signature.

## Plugging in a real bank (NPCI)

UPI has no public NPCI sandbox. Access comes through a sponsor bank (a PSP) or a payment company, which provides an SDK or
an API gateway. Everything Vaani asks of UPI goes through the two interfaces in `upi.py`, and each method is one NPCI API:

| Method | Question | NPCI API |
|---|---|---|
| `PayerBank.accounts(mobile)` | Which accounts can this number pay from? | ReqListAccount |
| `PayerBank.balance(mobile, account, cred)` | How much is in it? `None` if the bank needs the PIN first | ReqBalEnq |
| `UPIRail.resolve(handle)` | Whose number or UPI ID is this? | ReqValAdd (or the UPI Number mapper) |
| `UPIRail.pay(order)` | Move the money | ReqPay |
| `UPIRail.status(txn_id)` | What happened to that payment? | ReqChkTxn |

Two class attributes tell the engine what the bank does itself:

- `money_in_vaani = False`: the bank holds the money. Vaani records each payment but moves no balance, and does not make
  test accounts.
- `pin_at_bank = True`: the bank checks the UPI PIN. Vaani stores no PIN of its own and skips "Create your PIN" at sign-up.
  The PIN typed at payment time reaches `pay()` as `order.cred`. The bank's "wrong PIN" answer (`ZM`) and "not enough money"
  answer (`Z9`) are read out plainly.

To connect a bank:

1. Fill in the five methods of `NPCIUPI` with your sponsor bank's SDK or gateway calls, and set `handle` to its UPI handle.
2. Set `VAANI_UPI_RAIL=npci`.

The conversation, the page, the limits and the ledger do not change. `test_a_real_bank_plugs_in_by_implementing_the_two_interfaces`
runs a complete stand-in bank through sign-up, balance, a payment, a wrong PIN and a PIN-protected balance.

What a real bank needs **outside** these interfaces:

- **A native app for the PIN.** NPCI requires the UPI PIN to be typed into its Common Library (CL), which runs inside an
  Android or iOS app, not a web page. The CL returns an encrypted credential block; pass it through unchanged as `cred`.
  The web page's keypad is the demo's stand-in for that screen.
- **Device binding.** At sign-up the app sends an SMS from the phone's own SIM to the bank's number, which proves the SIM is
  in this phone. This is part of the bank's SDK.
- **UPI PIN setup** with the bank (ReqRegMob, using debit card details). Vaani's sign-up would hand over to it.
- **Balance with the PIN.** Most banks answer a balance only with the PIN. Until the app collects it for balance
  enquiries, Vaani says "Your bank shows the balance only after you enter your UPI PIN".
- **Approval and certification** by the sponsor bank and NPCI, and their security audit.

**Cashfree** (`VAANI_UPI_RAIL=cashfree`) is a payouts API: it pays out from a business account, which makes it right for
testing name lookups and payouts, but it is not a user's own bank. It was written from Cashfree's documentation and tested
against a mocked Cashfree. It has not yet run against the live sandbox.

### Real UPI IDs with test money

When someone types or says a number, the sandbox shows a made-up UPI ID (`9847654321@vaani`) and, for numbers outside
the demo, no name. To show the number's **actual** UPI ID and the name registered at the bank while every payment stays
test money, set `VAANI_UPI_LOOKUP=cashfree` with the Cashfree keys. `upi.LookupSandbox` then:

- looks up any number or UPI ID outside the demo with Cashfree's `validatePayout` (`phone` or `vpa` in, `vpa`,
  `name_at_bank` and, with Cashfree's advanced details turned on, `ifsc_details.bank` out);
- keeps the demo directory's fictional people, the test payees and `@vaani` IDs in the sandbox, so a made-up name is
  never looked up on real UPI;
- pays every payee with test money in Vaani's ledger. Nothing is ever sent to the real UPI ID;
- falls back to the sandbox if Cashfree cannot answer. The card then says "Vaani Sandbox Bank", so a sandbox answer is
  never mistaken for a real one.

The page needs no change: the UPI ID, name and bank come through the same fields.

What it takes to see real people's UPI IDs:

- **Cashfree production keys** (`CASHFREE_BASE_URL=https://api.cashfree.com/payout`). Cashfree's sandbox only knows its
  own test payees (`success@upi`, `9999999999`), never real numbers. Production needs a KYC-verified business account,
  UPI validation turned on by Cashfree (their Support Form), and the server's IP addresses whitelisted. Lookups are
  usually charged per call; check your Cashfree plan.
- **Consent and purpose.** A lookup reveals the name a person registered with their bank. Use it only to confirm a payee
  the user is about to pay, as UPI apps do, and say so in the privacy notice.
- **Without a provider:** `VAANI_UPI_PEOPLE` lists payees by hand (`upi.ListedUPI`): `mobile, name at the bank, UPI ID,
  bank`, one per line or separated by `;`. Vaani shows their real UPI ID and bank when their number is typed or said,
  and asks Cashfree (if set up) or the sandbox about everyone else. It looks nothing up, so keep it to people who agreed,
  and keep it in the host's settings: the repository is public. Payments to them stay test money.
- Other providers with a mobile-number-to-UPI-ID lookup (Razorpay, PayU, Decentro) fit the same place: write a
  `resolve()` for them and pass it to `LookupSandbox`.

## Sign-in codes (OTP)

`otp.py` has one interface: `send(mobile)` sends a code and returns where it went (`XXXXXX3210`), and `check(mobile, code)`
says whether it is right. Today `DemoOtp` sends nothing; the code is always 1234, and the page says "We have sent a one-time
code to your mobile ending 3210" with a "Demo: your code is 1234" note.

**Why no real SMS in the demo.** SMS to Indian numbers must use a sender ID and message template registered on the
operators' DLT platform. That needs a registered business and takes days. The quick options all have a catch:

- **Twilio Verify trial:** sends only to numbers you verify first (up to five), and the trial ends after 30 days.
- **Firebase phone sign-in:** needs a billing account (the Blaze plan).
- **Indian SMS gateways** (MSG91, Fast2SMS and others): need paid credits, and DLT registration or the provider's own approval.

**To add one:**

1. Write `SmsOtp.send` and `SmsOtp.check` with the provider's "send verification" and "check verification" calls. If the
   provider only sends text, make a random 4-digit code yourself, keep only its hash with a 5-minute expiry, and count
   wrong tries. The page's keypad takes 4 digits.
2. Set `ready = True` and `VAANI_OTP=sms`. Keys come from environment variables and never reach the page.
3. Until then, `VAANI_OTP=sms` falls back to the demo code, so sign-in never breaks.

## State on Vercel

Vercel runs several copies of the server, each with its own memory and its own `/tmp` database. So:

- A login is a signed token, valid for 24 hours.
- Every answer carries a signed, compressed copy of that user's state: profile, balances, recent payments, contacts,
  passkeys and where the conversation is. The browser sends it back with the next request, and a copy that has not seen the
  latest state loads it first (`export_state`, `import_state`).

Set `VAANI_SECRET` to the same long random value on every copy. The voiceprint is not part of this: it stays in the browser.

## Data (SQLite)

| Table | Holds |
|---|---|
| `profiles` | name, languages, voice speed, PIN hash (PBKDF2, 100,000 rounds), main account, emergency contact |
| `accounts` | test accounts and balances; for a real bank, only its account references (no balance) |
| `contacts` | the 1,000-entry demo directory, and each user's own contacts (`owner` set) |
| `pending_transfers` | every payment from prepare to its end: pending, processing, success, failed, cancelled, expired |
| `transfers`, `ledger_entries` | completed payments with their UPI reference, and the double-entry ledger for test money |
| `passkeys` | public keys for fingerprint or face approval |
| `audit_logs` | sign-ups, wrong PINs, payments sent to UPI, settings changes |

## Adding a language

1. Add the code to `LANGS` and `LI` in `app.py` and give every reply in `M` a version in the new language (as Hindi does in
   `HI`).
2. Add its words to the word lists (`SEND`, `BAL`, `YES`, `NO` and the others), its number words to an amount parser, and
   its script to `roman()` so names match across scripts.
3. On the page, add the prompts to `P`, the recogniser code to `recLang()`, the voice to `pickVoice()`, a choice at sign-up
   and in Settings, and teaching sentences to `VSENT`.
4. Add tests in `test_flow.py` (the Hindi tests are a template).

## Honest limits

- Test money only. The sandbox's bank-registered names exist only for the 1,000 directory entries and the test numbers
  `6000000001`–`6000000003`. Vaani will not pay another number it cannot name, unless it is in the user's own contacts.
- Understanding is rule-based. It handles the phrasings in the tests and many more, but not everything people say.
- `NPCIUPI` and `SmsOtp` are skeletons; the Cashfree adapter has not run against the live sandbox.
- The voice check has been tested with synthetic voices in Chrome and Edge, not yet on many real voices and phones.
