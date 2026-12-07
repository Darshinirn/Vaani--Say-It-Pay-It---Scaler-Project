"""Vaani v3: voice-first banking assistant prototype. TEST MONEY ONLY.

Speech is recognised by OpenAI Whisper when OPENAI_API_KEY is set (server side only), otherwise by the browser.
Understanding is rule-based in both cases (no LLM). Every financial change goes through
prepare_transfer -> confirm_transfer (PIN, revalidation, atomic double-entry, idempotent).
Tables mirror the planned Supabase schema; this prototype runs on SQLite.
"""
import asyncio, base64, difflib, hashlib, hmac, json, os, random, re, secrets, sqlite3, time, uuid, zlib
from contextlib import closing
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE = Path(__file__).parent
# Vercel only allows writing to /tmp (and each Vercel instance has its own copy, so demo data can reset there).
DB = os.environ.get("VAANI_DB") or ("/tmp/vaani.db" if os.environ.get("VERCEL") else "vaani.db")
OTP = "1234"                                   # fixed TEST code, not real SMS
PER_TXN, PER_DAY, EXPIRY, MAX_TRIES, LOCK_SECS = 5000, 10000, 300, 3, 300
app = FastAPI(title="Vaani (test money only)")
now = time.time
def db():
    c = sqlite3.connect(DB, isolation_level=None, timeout=10); c.row_factory = sqlite3.Row
    c.execute("pragma foreign_keys=on"); return c

SCHEMA = """
create table if not exists accounts(id text primary key, kind text, owner_mobile text, holder text, label text,
  acct_no text unique, balance integer check(balance>=0), active integer default 1);
create table if not exists profiles(id text primary key, mobile text unique, name text, lang text, pin_salt blob, pin_hash blob,
  pin_fails integer default 0, locked_until real default 0, primary_account text references accounts(id),
  emerg_name text, emerg_mobile text, created real, speak text default 'mixed', rate real default 1.0);
create table if not exists contacts(id integer primary key, name text, category text, city text, mobile text unique,
  account_id text references accounts(id), active integer default 1);
create table if not exists beneficiaries(profile_id text references profiles(id), contact_id integer references contacts(id),
  verified_at real, primary key(profile_id, contact_id));
create table if not exists pending_transfers(id text primary key, profile_id text references profiles(id), from_account text references accounts(id),
  contact_id integer references contacts(id), to_account text references accounts(id), amount integer check(amount>0),
  status text, idem_key text unique, expires_at real, created real);
create table if not exists transfers(id text primary key, pending_id text unique references pending_transfers(id),
  from_account text, to_account text, amount integer, status text, created real);
create table if not exists ledger_entries(id integer primary key autoincrement, transfer_id text references transfers(id), account_id text, delta integer);
create table if not exists audit_logs(id integer primary key autoincrement, ts real, profile_id text, event text, detail text);
create index if not exists ix_contact_name on contacts(name); create index if not exists ix_ledger on ledger_entries(transfer_id);
create index if not exists ix_pending on pending_transfers(profile_id, status);
create table if not exists user_state(mobile text primary key, pid text, ver integer);"""

DEMO = {"9000000001": ("Lakshmi Nair", [("Savings", 12450), ("Salary", 30500), ("Pension", 8200)]),
        "9000000002": ("Joseph Mathew", [("Savings", 18000), ("Current", 42000), ("Joint", 6400)]),
        "9000000003": ("Meera Das", [("Savings", 9300), ("Student", 2100)]),
        "9000000004": ("Anil Pillai", [("Savings", 15100), ("Recurring", 25000)])}   # 10 accounts, 4 identities
FIRST = "Ashok Anitha Ravi Ravindran Fathima Sreejith Meera Joseph Suresh Lekha Nikhil Divya Arun Sneha Mohammed Abdul Remya Vishnu Gopika Thomas Mary Biju Soumya Hari Deepa Anil Kavya Rahul Shiny".split()
LAST = "Nair Menon Kumar Pillai Thomas Mathew Kurian Das Varma Iyer Rahman Ali Joseph George Krishnan Warrier Panicker Sharma Chacko".split()
CITY = "Kochi Thrissur Kozhikode Thiruvananthapuram Kannur Kollam Palakkad Alappuzha Kottayam Malappuram".split()
PRE = ["Sree Krishna", "Malabar", "Kerala", "Lakshmi", "Annapoorna", "Royal", "New Star", "Green Leaf", "Blue Bay", "Hill View", "Mango", "Coastal",
       "Sunrise", "Pearl", "Spice Route", "Banyan", "Lotus", "Palm", "Monsoon", "Backwater", "Coconut", "Cardamom", "Nila", "Periyar", "Vembanad"]
KINDS = {"Shop": ["Stores", "Provisions", "Medicals", "Textiles", "Hardware", "Bakery"], "Restaurant": ["Restaurant", "Cafe", "Tea Shop", "Meals Hotel"],
         "Small business": ["Tailoring", "Electricals", "Printers", "Salon", "Auto Works"], "Merchant": ["Mobile Hub", "Gas Agency", "Milk Society", "Fuel Station"]}
ANCHORS = [("Priya Nair", "Kochi", "9847654321"), ("Priya Menon", "Thrissur", "9846510987"), ("Priya Das", "Kollam", "9895201188"),
           ("Ashok Kumar", "Kochi", "9847112233"), ("Sreejith Nair", "Thrissur", "9961003344"), ("Ravi Kumar", "Kozhikode", "9745551212")]

def seed(c):
    for mob, (name, accts) in DEMO.items():
        for k, (label, bal) in enumerate(accts):
            c.execute("insert into accounts values(?,?,?,?,?,?,?,1)", (f"a{mob[-1]}{k}", "demo", mob, name, label,
                      f"5010{mob[-1]}{k}{random.Random(mob + str(k)).randint(100000, 999999)}", bal))
    rng = random.Random(7); used = {a[0] for a in ANCHORS}; mobs = {a[2] for a in ANCHORS}
    rows = [(n, "Person", ci, m) for n, ci, m in ANCHORS]
    while len(rows) < 506:
        n = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        if n in used: continue
        used.add(n); m = "9" + "".join(str(rng.randint(0, 9)) for _ in range(9))
        if m in mobs: continue
        mobs.add(m); rows.append((n, "Person", rng.choice(CITY), m))
    seen = set()
    while len(rows) < 1006:
        cat = rng.choice(list(KINDS)); n = f"{rng.choice(PRE)} {rng.choice(KINDS[cat])}"; ci = rng.choice(CITY)
        m = "9" + "".join(str(rng.randint(0, 9)) for _ in range(9))
        if (n, ci) in seen or m in mobs: continue
        seen.add((n, ci)); mobs.add(m); rows.append((n, cat, ci, m))
    rows = rows[:1000]
    for i, (n, cat, ci, m) in enumerate(rows, 1):
        c.execute("insert into accounts values(?,?,?,?,?,?,?,1)", (f"c{i}", "receiving", None, n, "Receiving", f"7{i:011d}", rng.randint(500, 20000)))
        c.execute("insert into contacts values(?,?,?,?,?,?,1)", (i, n, cat, ci, m, f"c{i}"))

ACCT_LABELS = ["Savings", "Salary", "Pension", "Current", "Joint", "Student"]
def ensure_accounts(mobile):
    """Any 10-digit number gets its own fictional demo accounts (the same number always gets the same ones)."""
    with closing(db()) as c:
        if c.execute("select 1 from accounts where owner_mobile=?", (mobile,)).fetchone(): return
        r = random.Random("vaani" + mobile); labels = r.sample(ACCT_LABELS, r.choice([2, 3]))
        try:
            c.execute("begin immediate")                       # take the write lock first: two requests at once cannot deadlock
            if c.execute("select 1 from accounts where owner_mobile=?", (mobile,)).fetchone(): c.execute("rollback"); return
            for k, label in enumerate(labels):
                while True:
                    no = f"5010{mobile[-4:]}{k}{r.randint(100000, 999999)}"
                    if not c.execute("select 1 from accounts where acct_no=?", (no,)).fetchone(): break
                c.execute("insert into accounts values(?,?,?,?,?,?,?,1)", (f"u{mobile}_{k}", "demo", mobile, "", label, no, r.randrange(3000, 60000, 50)))
            c.execute("commit")
        except sqlite3.IntegrityError: c.execute("rollback")          # a parallel request created them first

CONTACTS, CBY = [], {}                             # contacts, and the same by id
def load_contacts():
    CONTACTS.clear(); CBY.clear()
    with closing(db()) as c:
        for r in c.execute("select * from contacts where active=1"):
            d = dict(r); d["tok"] = re.findall(r"[a-z]+", d["name"].lower()); d["ctok"] = [d["city"].lower()]; CONTACTS.append(d); CBY[d["id"]] = d
def init(reset=False):
    if reset:
        for f in (DB, DB + "-wal", DB + "-shm"):
            if os.path.exists(f): os.remove(f)
    with closing(db()) as c:
        c.execute("pragma journal_mode=wal")                  # reads and writes from parallel requests do not block each other
        c.executescript(SCHEMA)
        if not c.execute("select 1 from accounts").fetchone():    # one transaction: ~2,000 rows in well under a second
            c.execute("begin"); seed(c); c.execute("commit")
    load_contacts()
init()
S = {}                                             # dialog sessions (also carried in each user's state, below)

# ---------- logins and user state that any server copy can pick up ----------
# Hosts like Vercel run several copies of this server, each with its own memory and its own /tmp database. So a login
# is a signed token, and the browser carries a signed copy of the user's own state (profile, balances, recent payments,
# where the conversation is) and sends it with each request; a copy that has not seen the latest state loads it first.
# Set VAANI_SECRET to the same value on every copy. Docker runs one copy and works without it.
SECRET = os.environ.get("VAANI_SECRET", "").strip().encode() or secrets.token_bytes(32)
TOKEN_HOURS = 24
def sign(data): return hmac.new(SECRET, data.encode(), hashlib.sha256).hexdigest()[:40]
def make_token(mobile): body = f"{mobile}.{int(now())}"; return f"{body}.{sign(body)}"
def token_mobile(tok):
    parts = (tok or "").split(".")
    if len(parts) != 3 or not parts[1].isdigit() or not hmac.compare_digest(parts[2], sign(f"{parts[0]}.{parts[1]}")): return None
    return parts[0] if now() - int(parts[1]) < TOKEN_HOURS * 3600 else None

P_COLS = ["id", "mobile", "name", "lang", "pin_salt", "pin_hash", "pin_fails", "locked_until", "primary_account", "emerg_name",
          "emerg_mobile", "created", "speak", "rate"]
PEND_COLS = ["id", "profile_id", "from_account", "contact_id", "to_account", "amount", "status", "idem_key", "expires_at", "created"]
TR_COLS = ["id", "pending_id", "from_account", "to_account", "amount", "status", "created"]
SESS_KEYS = ["state", "lang", "fails", "menu", "amt", "pend", "last"]
def pin_mask(salt, data):   # the browser's copy holds the PIN hash masked with the server secret, so it cannot be guessed offline
    key = hmac.new(SECRET, b"pin" + salt, hashlib.sha256).digest()
    return bytes(a ^ b for a, b in zip(data, key))
def ins(c, table, cols, row): c.execute(f"insert into {table}({','.join(cols)}) values({','.join('?' * len(cols))})", row)

def snapshot(mobile):
    """One user's state as plain data, with a fingerprint `h` of its content; None before sign-up."""
    with closing(db()) as c:
        p = c.execute("select * from profiles where mobile=?", (mobile,)).fetchone()
        if not p: return None
        pid = p["id"]; prof = [p[k] for k in P_COLS]
        prof[4], prof[5] = p["pin_salt"].hex(), pin_mask(p["pin_salt"], p["pin_hash"]).hex()
        acc = [[r["id"], r["balance"]] for r in c.execute("select id, balance from accounts where owner_mobile=? order by id", (mobile,))]
        pend = [[r[k] for k in PEND_COLS] for r in c.execute("select * from pending_transfers where profile_id=? order by created desc limit 10", (pid,))]
        ids = [r[0] for r in pend]
        tr = [[r[k] for k in TR_COLS] for r in c.execute(f"select * from transfers where pending_id in ({','.join('?' * len(ids))}) order by created", ids)] if ids else []
    s = S.get(pid)
    sess = s and [s[k] for k in SESS_KEYS] + [s["contact"]["id"] if s["contact"] else None, [x["id"] for x in s["cands"]], [x["id"] for x in s["pool"]]]
    body = {"m": mobile, "pid": pid, "p": prof, "a": acc, "pt": pend, "t": tr, "s": sess}
    body["h"] = hashlib.sha256(json.dumps(body, separators=(",", ":"), sort_keys=True).encode()).hexdigest()[:20]
    return body

def retry_locked(fn, *a, tries=5):   # parallel requests can briefly find the database busy: wait a moment and try again
    for i in range(tries):
        try: return fn(*a)
        except sqlite3.OperationalError:
            if i == tries - 1: raise
            time.sleep(0.1 * (i + 1))

def export_state(mobile):
    """Signed, compressed copy of one user's state for the browser to carry; None before sign-up (or if the database stays busy:
    the browser then keeps the copy it has)."""
    try: return retry_locked(_export_state, mobile)
    except Exception: return None
def _export_state(mobile):
    body = snapshot(mobile)
    if not body: return None
    with closing(db()) as c:
        row = c.execute("select ver from user_state where mobile=? and pid=?", (mobile, body["pid"])).fetchone()
        body["ver"] = (row["ver"] if row else 0) + 1
        c.execute("insert or replace into user_state values(?,?,?)", (mobile, body["pid"], body["ver"]))
    data = base64.urlsafe_b64encode(zlib.compress(json.dumps(body, separators=(",", ":")).encode(), 9)).decode()
    return f"{data}.{sign(data)}"

def wipe_profile(c, pid):
    for sql in ("delete from ledger_entries where transfer_id in (select t.id from transfers t join pending_transfers p on p.id=t.pending_id where p.profile_id=?)",
                "delete from transfers where pending_id in (select id from pending_transfers where profile_id=?)",
                "delete from pending_transfers where profile_id=?", "delete from beneficiaries where profile_id=?", "delete from profiles where id=?"):
        c.execute(sql, (pid,))

def import_state(token):
    """Load the state a browser carries unless this server copy already holds the same content (compared by fingerprint).
    The browser's copy is the truth; only actions (sign-up, settings, a turn, a payment step) hand it a new one, one at a time."""
    try: retry_locked(_import_state, token)
    except Exception: pass                          # the request then runs on what this copy has
def _import_state(token):
    try:
        data, sig = token.rsplit(".", 1)
        if not hmac.compare_digest(sig, sign(data)): return
        st = json.loads(zlib.decompress(base64.urlsafe_b64decode(data.encode())))
        mobile, pid, ver = st["m"], st["pid"], int(st["ver"])
        if not re.fullmatch(r"\d{10}", mobile): return
    except Exception: return
    local = snapshot(mobile)
    if local and local["pid"] == pid and local["h"] == st.get("h"):    # same content already here: only adopt the version number
        with closing(db()) as c: c.execute("insert or replace into user_state values(?,?,?)", (mobile, pid, ver))
        return
    ensure_accounts(mobile)
    c = db()
    try:
        c.execute("begin immediate")
        old = c.execute("select id from profiles where mobile=?", (mobile,)).fetchone()
        prof = list(st["p"]); salt = bytes.fromhex(prof[4]); prof[4], prof[5] = salt, pin_mask(salt, bytes.fromhex(prof[5]))
        if old and old["id"] == pid:                # same sign-up: rewrite the carried payments, keep older history and its ledger
            ids = [r[0] for r in st["pt"]]
            if ids:
                q = ",".join("?" * len(ids))
                c.execute(f"delete from ledger_entries where transfer_id in (select id from transfers where pending_id in ({q}))", ids)
                c.execute(f"delete from transfers where pending_id in ({q})", ids)
                c.execute(f"delete from pending_transfers where id in ({q})", ids)
            c.execute("update pending_transfers set status='cancelled' where profile_id=? and status='pending'", (pid,))   # never seen by the browser
            c.execute(f"update profiles set {', '.join(k + '=?' for k in P_COLS[1:])} where id=?", prof[1:] + [pid])
        else:                                       # nothing here yet, or another sign-up on this number: replace it
            if old: wipe_profile(c, old["id"])
            ins(c, "profiles", P_COLS, prof)
        for aid, bal in st["a"]: c.execute("update accounts set balance=? where id=? and owner_mobile=?", (bal, aid, mobile))
        for r in st["pt"]: ins(c, "pending_transfers", PEND_COLS, r)
        for r in st["t"]:                           # each payment keeps its two ledger entries
            ins(c, "transfers", TR_COLS, r)
            c.execute("insert into ledger_entries(transfer_id,account_id,delta) values(?,?,?),(?,?,?)", (r[0], r[2], -r[4], r[0], r[3], r[4]))
        c.execute("insert or replace into user_state values(?,?,?)", (mobile, pid, ver))
        c.execute("commit")
    except Exception as e:
        try: c.execute("rollback")
        except Exception: pass
        if isinstance(e, sqlite3.OperationalError): raise   # busy: retry_locked tries again
        return
    finally: c.close()
    s = st.get("s")
    if not s: S.pop(pid, None); return
    d = dict(zip(SESS_KEYS, s[:len(SESS_KEYS)]))
    d.update(contact=CBY.get(s[7]), cands=[CBY[i] for i in s[8] if i in CBY], pool=[CBY[i] for i in s[9] if i in CBY])
    S[pid] = d

def audit(c, pid, ev, detail=""): c.execute("insert into audit_logs(ts,profile_id,event,detail) values(?,?,?,?)", (now(), pid, ev, detail))
def hpin(pin, salt): return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, 100_000)
def mask(no): return "XXXXXX" + no[-4:]
def day0(): return now() - now() % 86400

# ---------- what Vaani says: English, Malayalam ----------
M = {
 "welcome_new": ("Welcome to Vaani, {n}. You can check your balance or send money. What would you like to do?", "വാണിയിലേക്ക് സ്വാഗതം, {n}. ബാലൻസ് നോക്കാം, പണം അയക്കാം. എന്താണ് ചെയ്യേണ്ടത്?"),
 "welcome_back": ("Welcome back, {n}. What would you like to do today?", "വീണ്ടും സ്വാഗതം, {n}. ഇന്ന് എന്താണ് ചെയ്യേണ്ടത്?"),
 "bal": ("The balance in your {acct} account is {a} rupees.", "നിങ്ങളുടെ {acct} അക്കൗണ്ടിലെ ബാലൻസ് {a} രൂപയാണ്."),
 "noheard": ("I couldn't hear that clearly. Please say it again.", "വ്യക്തമായി കേട്ടില്ല. ദയവായി ഒന്നുകൂടി പറയൂ."),
 "numbers": ("Let's use numbers. Say one for balance, two to send money, three for recent payments.", "നമുക്ക് അക്കങ്ങൾ ഉപയോഗിക്കാം. ബാലൻസിന് ഒന്ന്, പണം അയക്കാൻ രണ്ട്, അവസാന ഇടപാടുകൾക്ക് മൂന്ന് എന്ന് പറയൂ."),
 "unknown": ("I can check your balance, send money, find a contact, read recent payments, check payment status, change language, or call your emergency contact.", "ബാലൻസ് നോക്കാനും പണം അയക്കാനും കോൺടാക്റ്റ് കണ്ടെത്താനും ഇടപാടുകൾ കേൾക്കാനും സ്റ്റാറ്റസ് അറിയാനും ഭാഷ മാറ്റാനും അടിയന്തര കോൺടാക്റ്റിനെ വിളിക്കാനും എനിക്ക് കഴിയും."),
 "askpayee": ("Who should I send it to?", "ആർക്കാണ് അയക്കേണ്ടത്?"),
 "askamt": ("How much should I send to {n}?", "{n}-ന് എത്ര രൂപ അയക്കണം?"),
 "notfound": ("That contact is not available in the demo directory. Nothing was prepared.", "ആ കോൺടാക്റ്റ് ഡെമോ ഡയറക്ടറിയിൽ ലഭ്യമല്ല. ഒന്നും തയ്യാറാക്കിയില്ല."),
 "found": ("I found {n} in {c}. The registered mobile number ends in {l}. Do you want to send money to this person? Say yes or no.", "{c}-ലെ {n} കണ്ടു. രജിസ്റ്റർ ചെയ്ത മൊബൈൽ നമ്പർ {l}-ൽ അവസാനിക്കുന്നു. ഈ ആൾക്ക് പണം അയക്കണോ? അതെ അല്ലെങ്കിൽ വേണ്ട എന്ന് പറയൂ."),
 "pick": ("I found {o}. Say one, two or three.", "{o} കണ്ടു. ഒന്ന്, രണ്ട് അല്ലെങ്കിൽ മൂന്ന് എന്ന് പറയൂ."),
 "narrow": ("I found {k} contacts with that name. Please say the full name, the city or the last four digits of the mobile number.", "ആ പേരിൽ {k} കോൺടാക്റ്റുകൾ ഉണ്ട്. മുഴുവൻ പേരോ നഗരമോ മൊബൈലിന്റെ അവസാന നാല് അക്കങ്ങളോ പറയൂ."),
 "contacts": ("I found {o}.", "{o} കണ്ടു."),
 "confirm_pay": ("You are sending {a} rupees from your {acct} account to {n}. Please enter your four-digit PIN on the keypad to authorise this simulated payment.", "നിങ്ങളുടെ {acct} അക്കൗണ്ടിൽ നിന്ന് {n}-ന് {a} രൂപ അയക്കുന്നു. ഈ ഡെമോ പേയ്മെന്റ് അംഗീകരിക്കാൻ കീപാഡിൽ നാലക്ക പിൻ നൽകൂ."),
 "pinvoice": ("Please type your PIN on the keypad. Never say your PIN aloud.", "പിൻ കീപാഡിൽ ടൈപ്പ് ചെയ്യൂ. പിൻ ഒരിക്കലും ഉറക്കെ പറയരുത്."),
 "badpin": ("That PIN was not correct. Nothing was sent. You have {k} attempts left.", "പിൻ തെറ്റാണ്. പണം അയച്ചില്ല. ഇനി {k} ശ്രമങ്ങൾ ബാക്കിയുണ്ട്."),
 "locked": ("Too many wrong PINs. Payments are locked for 5 minutes. Nothing was sent.", "തെറ്റായ പിൻ ഒരുപാട് തവണ നൽകി. 5 മിനിറ്റ് പേയ്മെന്റുകൾ ലോക്ക് ചെയ്തു. പണം അയച്ചില്ല."),
 "expired": ("That payment request expired. Nothing was sent. Please start again.", "ആ പേയ്മെന്റ് അഭ്യർത്ഥനയുടെ സമയം കഴിഞ്ഞു. പണം അയച്ചില്ല. വീണ്ടും തുടങ്ങൂ."),
 "success": ("Your payment of {a} rupees to {n} was successful. Your remaining balance is {b} rupees.", "{n}-ന് {a} രൂപ വിജയകരമായി അയച്ചു. നിങ്ങളുടെ ബാക്കി ബാലൻസ് {b} രൂപ."),
 "failed": ("The payment could not be completed: {r}", "പേയ്മെന്റ് പൂർത്തിയായില്ല: {r}"),
 "cancelled": ("Cancelled. Nothing was sent.", "റദ്ദാക്കി. പണം അയച്ചിട്ടില്ല."),
 "over": ("That is more than the test limit of {lim} rupees per payment. Nothing was prepared.", "ഇത് ഒരു പേയ്മെന്റിനുള്ള പരിധിയായ {lim} രൂപയിൽ കൂടുതലാണ്. ഒന്നും തയ്യാറാക്കിയില്ല."),
 "daylim": ("That would pass today's test limit of {lim} rupees. Nothing was prepared.", "ഇത് ഇന്നത്തെ പരിധിയായ {lim} രൂപ കടക്കും. ഒന്നും തയ്യാറാക്കിയില്ല."),
 "nobal": ("Your balance is not enough for that. Nothing was sent.", "ബാലൻസ് മതിയാകില്ല. പണം അയച്ചില്ല."),
 "badamt": ("The amount must be more than zero.", "തുക പൂജ്യത്തിൽ കൂടുതലായിരിക്കണം."),
 "noacct": ("I could not find your primary account.", "നിങ്ങളുടെ പ്രധാന അക്കൗണ്ട് കണ്ടെത്താനായില്ല."),
 "missing": ("I could not find that payment request.", "ആ പേയ്മെന്റ് അഭ്യർത്ഥന കണ്ടെത്താനായില്ല."),
 "scam": ("This may be a fraud. I have stopped. Please talk to a family member before paying anyone.", "ഇത് തട്ടിപ്പാകാം. ഞാൻ നിർത്തി. പണം നൽകും മുമ്പ് വീട്ടിലുള്ളവരോട് സംസാരിക്കൂ."),
 "hist": ("Your last payments: {i}.", "അവസാന ഇടപാടുകൾ: {i}."),
 "nohist": ("You have no payments yet.", "ഇതുവരെ ഇടപാടുകളൊന്നുമില്ല."),
 "status": ("Your last payment: {a} rupees to {n}, {s}.", "അവസാന പേയ്മെന്റ്: {n}-ന് {a} രൂപ, {s}."),
 "yesno": ("Please say yes or no. You can also tap Yes or No on the screen.", "അതെ അല്ലെങ്കിൽ വേണ്ട എന്ന് പറയൂ. സ്ക്രീനിലെ ബട്ടണും തൊടാം."),
 "emerg_ask": ("Shall I call your emergency contact, {n}? Say yes or no.", "{n}-നെ വിളിക്കട്ടെ? അതെ അല്ലെങ്കിൽ അല്ല എന്ന് പറയൂ."),
 "emerg_none": ("You have not added an emergency contact.", "നിങ്ങൾ അടിയന്തര കോൺടാക്റ്റ് ചേർത്തിട്ടില്ല."),
 "emerg_call": ("Calling {n} now. This is a demo, so no real call is made.", "{n}-നെ വിളിക്കുന്നു. ഇത് ഡെമോ ആയതിനാൽ യഥാർത്ഥ കോൾ പോകില്ല."),
 "lang_en": ("Okay, I will reply in English.", "ശരി, ഇനി ഇംഗ്ലീഷിൽ മറുപടി നൽകാം."),
 "lang_ml": ("Okay, I will reply in Malayalam.", "ശരി, ഇനി മലയാളത്തിൽ മറുപടി നൽകാം."),
 "bye": ("Okay. Say Hey Vaani whenever you need me.", "ശരി. ആവശ്യമുള്ളപ്പോൾ ഹേ വാണി എന്ന് വിളിക്കൂ."),
 "lang_keep": ("I will keep replying in {ln}. To change it, open Settings, or say: change language.", "ഞാൻ {ln}-ൽ തന്നെ മറുപടി നൽകും. മാറ്റാൻ സെറ്റിംഗ്സ് തുറക്കൂ, അല്ലെങ്കിൽ ഭാഷ മാറ്റൂ എന്ന് പറയൂ."),
}
# Every Malayalam reply also gets its English twin (EN_OF), so a browser with no Malayalam voice can say the same reply
# naturally in English while the screen shows Malayalam. Cleared at the start of each request.
EN_OF = {}
def t(key, lang, **kw):
    if lang != "ml": return M[key][0].format(**kw)
    msg = M[key][1].format(**kw)
    EN_OF[msg] = M[key][0].format(**{k: EN_OF.get(v, v) if isinstance(v, str) else v for k, v in kw.items()})
    return msg
def t2(key, lang, parts):   # a reply built from parts that are themselves worded per language: parts(lang) -> fields
    msg = t(key, lang, **parts(lang))
    if lang == "ml": EN_OF[msg] = t(key, "en", **parts("en"))
    return msg

# ---------- understanding English, Malayalam and Manglish ----------
def toks(x): return re.findall(r"[\w\u0d00-\u0d7f]+", x.lower())
def has(x, words): return any(w in x for w in words)
def sends(x): return has(x, SEND) or re.search(r"\bpay\b", x) is not None    # "pay" as a word, not "payment"
# Malayalam-script entries include English words as Chrome writes them when it listens in Malayalam ("സെൻഡ്" = send).
SCAM = ["kyc", "police", "arrest", "otp", "blocked", "പോലീസ്", "ഒടിപി", "ഓടിപി", "അറസ്റ്റ്", "കെവൈസി", "ബ്ലോക്ക്"]
CANCEL = ["cancel", "stop", "go back", "നിർത്ത", "റദ്ദ്", "റദ്ദാക്ക", "തിരികെ", "ക്യാൻസൽ", "കാൻസൽ", "സ്റ്റോപ്പ്"]
REPEAT = ["repeat", "again", "onnoode", "വീണ്ടും", "ഒന്നുകൂടി"]
BAL = ["balance", "paisa", "ബാലൻസ്", "ബാലന്‍സ്", "പൈസ"]
HIST = ["transaction", "history", "statement", "ഇടപാട്", "ട്രാൻസാക്ഷൻ", "ഹിസ്റ്ററി", "സ്റ്റേറ്റ്മെന്റ്"]
STATUS = ["status", "സ്റ്റാറ്റസ്"]
SEND = ["send", "transfer", "ayakk", "ayach", "kodukk", "അയക്ക", "അയയ്ക്ക", "ട്രാൻസ്ഫർ", "കൊടുക്ക", "സെൻഡ്", "സെന്റ്"]
EMERG = ["emergency", "അടിയന്തര", "എമർജൻസി"]       # always the emergency flow
HELP = ["help", "sahayam", "സഹായം", "ഹെൽപ്പ്"]     # emergency only when no payment is asked for ("help me send money")
FIND = ["find", "search", "contact", "കണ്ടുപിടി", "കോൺടാക്റ്റ്", "ഫൈൻഡ്", "സെർച്ച്"]
LANGW = ["language", "bhasha", "ഭാഷ"]
BYE = ["bye", "thank you", "thanks", "that's all", "that is all", "nothing else", "nanni", "നന്ദി", "mathi", "മതി", "pinne kaanam", "പിന്നെ കാണാം"]
# Includes how speech recognition often writes a short "yes" ("s", "yash"), and English said while it listens in Malayalam ("യെസ്").
YES = {"yes", "yeah", "yea", "ya", "yah", "yep", "yup", "s", "yas", "yash", "ok", "okay", "k", "correct", "right", "sure", "proceed",
       "confirm", "done", "fine", "go", "haan", "han", "ji", "athe", "aanu", "sheri", "seri", "sari", "venam", "uvvu",
       "ശരി", "ശെരി", "അതെ", "ആണ്", "ചെയ്യൂ", "വേണം", "ഉവ്വ്", "യെസ്", "യെസ", "ഓക്കെ", "ഓക്കേ", "ഒക്കെ"}
NO = {"no", "nope", "nah", "not", "don", "dont", "wrong", "nahi", "alla", "illa", "venda", "vendaa", "vendaam",
      "വേണ്ട", "വേണ്ടാ", "അല്ല", "ഇല്ല", "നോ"}
ORD = [{"1", "one", "onnu", "ഒന്ന്"}, {"2", "two", "randu", "രണ്ട്"}, {"3", "three", "moonnu", "മൂന്ന്"}]
# Malayalam and Manglish amounts add up word by word: "ആയിരത്തി അഞ്ഞൂറ്" / "aayirathi anjnooru" = 1000 + 500.
# Malayalam script: a word counts when it is a stem below plus one of the endings in ML_END (നൂറ്, നൂറ്റി, ആയിരം, ആയിരത്തി).
ML_NUM = {"ഒന്ന": 1, "രണ്ട": 2, "മൂന്ന": 3, "നാല": 4, "അഞ്ച": 5, "ആറ": 6, "ഏഴ": 7, "എട്ട": 8, "ഒമ്പത": 9, "ഒൻപത": 9,
          "പത്ത": 10, "ഇരുപത": 20, "മുപ്പത": 30, "നാല്പത": 40, "നാൽപത": 40, "അമ്പത": 50, "അൻപത": 50, "അറുപത": 60, "എഴുപത": 70, "എൺപത": 80,
          "തൊണ്ണൂറ": 90, "നൂറ": 100, "ഇരുന്നൂറ": 200, "മുന്നൂറ": 300, "നാനൂറ": 400, "അഞ്ഞൂറ": 500, "അറുന്നൂറ": 600, "എഴുന്നൂറ": 700,
          "എണ്ണൂറ": 800, "തൊള്ളായിര": 900, "ആയിര": 1000, "രണ്ടായിര": 2000, "മൂവായിര": 3000, "നാലായിര": 4000, "അയ്യായിര": 5000,
          "ആറായിര": 6000, "ഏഴായിര": 7000, "എണ്ണായിര": 8000, "ഒമ്പതിനായിര": 9000, "പതിനായിര": 10000,
          "പതിനൊന്ന": 11, "പന്ത്രണ്ട": 12, "പതിമൂന്ന": 13, "പതിനാല": 14, "പതിനഞ്ച": 15, "പതിനാറ": 16, "പതിനേഴ": 17,
          "പതിനെട്ട": 18, "പത്തൊമ്പത": 19, "പത്തൊൻപത": 19}
ML_END = {"", "്", "ു", "ം", "ി", "്റി", "്റ്", "്റു", "്തി", "്ത്", "്തു", "ത്തി", "ത്ത്", "ത്തു"}
CHILLU = {"ണ്‍": "ൺ", "ന്‍": "ൻ", "ര്‍": "ർ", "ല്‍": "ൽ", "ള്‍": "ൾ"}   # old-style chillu letters
MN = {"onnu": 1, "randu": 2, "rendu": 2, "moonnu": 3, "munnu": 3, "naalu": 4, "nalu": 4, "anju": 5, "aaru": 6, "ezhu": 7, "ettu": 8,
      "ombathu": 9, "onpathu": 9, "pathu": 10, "patthu": 10, "thonnooru": 90, "thonnootti": 90, "thonnuru": 90,
      "anjooru": 500, "anjuuru": 500, "anjootti": 500, "pathinonnu": 11, "panthrandu": 12, "pandrandu": 12, "pathimoonnu": 13,
      "pathinaalu": 14, "pathinalu": 14, "pathinanju": 15, "pathinaaru": 16, "pathinezhu": 17, "pathinettu": 18,
      "patthonpathu": 19, "pathonpathu": 19}                              # Manglish, exact words
for _v, _s in {20: "irupath", 30: "muppath", 40: "naalpath nalpath", 50: "ambath anpath", 60: "arupath", 70: "ezhupath", 80: "enpath embath"}.items():
    for _x in _s.split(): MN.update({_x + "u": _v, _x + "i": _v})
for _v, _s in {100: "", 200: "iru irun", 300: "mun munn", 400: "naa na", 500: "anj anjn", 600: "aru arun", 700: "ezhu ezhun", 800: "en enn"}.items():
    for _x in _s.split() or [""]: MN.update({_x + h: _v for h in ("nooru", "nootti", "noottu", "nuru")})
for _v, _s in {900: "thollaayira thollayira", 1000: "aayira ayira", 2000: "randaayira randayira", 3000: "moovaayira moovayira",
               4000: "naalaayira nalayira", 5000: "ayyaayira ayyayira", 6000: "aaraayira", 7000: "ezhaayira", 8000: "ennaayira",
               10000: "pathinaayira pathinayira"}.items():
    for _x in _s.split(): MN.update({_x + e: _v for e in ("m", "thi", "thu")})
MN_STEM = {k[:5] for k in MN if len(k) >= 6}     # an unknown word starting like a number ("ambathanju") makes the amount unsure
EN = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
      "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
      "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
MULT = {"hundred": 100, "thousand": 1000, "k": 1000, "lakh": 100000, "lakhs": 100000}
# Names and cities in Malayalam script, mapped to the directory's spelling. Stems without the final letter catch the
# forms used when paying someone ("കുമാറിന്" = to Kumar, "അനിലിന്" = to Anil).
ALIAS = {"പ്രിയ": "priya", "അശോക്": "ashok", "അശോക": "ashok ", "അനിത": "anitha", "രവി": "ravi", "രവീന്ദ്രൻ": "ravindran",
         "രവീന്ദ്രന": "ravindran ", "ഫാത്തിമ": "fathima", "ശ്രീജിത്ത്": "sreejith", "ശ്രീജിത്ത": "sreejith ", "മീര": "meera",
         "ജോസഫ്": "joseph", "ജോസഫ": "joseph ", "സുരേഷ്": "suresh", "സുരേഷ": "suresh ", "ദിവ്യ": "divya", "അരുൺ": "arun",
         "അരുണ": "arun ", "ലേഖ": "lekha", "നിഖിൽ": "nikhil", "നിഖില": "nikhil ", "സ്നേഹ": "sneha", "മുഹമ്മദ്": "mohammed",
         "മുഹമ്മദ": "mohammed ", "അബ്ദുൽ": "abdul", "അബ്ദുല": "abdul ", "രമ്യ": "remya", "വിഷ്ണു": "vishnu", "ഗോപിക": "gopika",
         "തോമസ്": "thomas", "തോമസ": "thomas ", "മേരി": "mary", "ബിജു": "biju", "സൗമ്യ": "soumya", "ഹരി": "hari", "ദീപ": "deepa",
         "അനിൽ": "anil", "അനില": "anil ", "കാവ്യ": "kavya", "രാഹുൽ": "rahul", "രാഹുല": "rahul ", "ഷൈനി": "shiny",
         "നായർ": "nair", "നായറ": "nair ", "മേനോൻ": "menon", "മേനോന": "menon ", "കുമാർ": "kumar", "കുമാറ": "kumar ",
         "പിള്ള": "pillai", "മാത്യു": "mathew", "കുര്യൻ": "kurian", "കുര്യന": "kurian ", "ദാസ്": "das", "ദാസ": "das ",
         "വർമ്മ": "varma", "അയ്യർ": "iyer", "അയ്യറ": "iyer ", "റഹ്മാൻ": "rahman", "റഹ്മാന": "rahman ", "ജോർജ്": "george",
         "ജോർജ": "george ", "കൃഷ്ണൻ": "krishnan", "കൃഷ്ണന": "krishnan ", "വാര്യർ": "warrier", "വാര്യറ": "warrier ",
         "പണിക്കർ": "panicker", "പണിക്കറ": "panicker ", "ശർമ്മ": "sharma", "ചാക്കോ": "chacko",
         "കൊച്ചി": "kochi", "തൃശ്ശൂർ": "thrissur", "തൃശൂർ": "thrissur", "കോഴിക്കോട്": "kozhikode", "തിരുവനന്തപുരം": "thiruvananthapuram",
         "കണ്ണൂർ": "kannur", "കൊല്ലം": "kollam", "പാലക്കാട്": "palakkad", "ആലപ്പുഴ": "alappuzha", "കോട്ടയം": "kottayam", "മലപ്പുറം": "malappuram"}
ALIAS_ORDER = sorted(ALIAS, key=len, reverse=True)   # longest first, so a full name wins over its stem
STOP = {"send", "transfer", "pay", "rupees", "rupee", "roopa", "rupa", "please", "the", "for", "kku", "inu", "and", "find", "search", "contact", "with", "from", "money", "mobile", "number"}
def mlfix(x):   # one spelling for Malayalam letters that can be typed two ways, and no invisible joiners
    for k, v in CHILLU.items(): x = x.replace(k, v)
    return x.replace("‍", "").replace("‌", "")
def norm(x):
    x = mlfix(x.lower())
    for k in ALIAS_ORDER: x = x.replace(k, " " + ALIAS[k] + " ")
    return x
def qtok(x): return [w for w in re.findall(r"[a-z]+", norm(x)) if len(w) > 2 and w not in STOP and not w.startswith(("ayakk", "ayach", "cheyy", "rupe", "transf", "kodukk"))]

UNSURE = -1
def ml_amount(x):
    """Malayalam/Manglish number words added up. None if there are none, UNSURE if a word looks like a number but is not
    understood. Units (1-9) count only next to a bigger number: "onnu"/"ഒന്ന്" is also a polite filler ("onnu ayakkamo")."""
    for k, v in CHILLU.items(): x = x.replace(k, v)
    x = x.replace("‍", "").replace("‌", ""); big = small = 0
    for w in re.findall(r"[a-z]+|[ഀ-ൿ]+", x):
        v = MN.get(w)
        if v is None and w[0] < "ഀ":
            if len(w) >= 6 and w[:5] in MN_STEM: return UNSURE
        elif v is None:
            stems = [s for s in ML_NUM if w.startswith(s)]
            if not stems: continue
            ok = [s for s in stems if w[len(s):] in ML_END]
            if not ok: return UNSURE
            v = ML_NUM[max(ok, key=len)]
        if v is None: continue
        if v < 10: small += v
        else: big += v
    return big + small if big else None

def amount(x):
    """Rupees in what was said, or None when there is no amount or it is unclear (then Vaani asks instead of guessing)."""
    x = re.sub(r"\b\d{10}\b", " ", x.lower()); m = re.search(r"(\d[\d,]*)(?:\s*(hundred|thousand|lakhs?|k)\b)?", x)
    if m: return int(m.group(1).replace(",", "")) * MULT.get(m.group(2), 1)
    ml = ml_amount(x)
    if ml is not None: return None if ml == UNSURE else ml
    cur = tot = 0; seen = False
    for w in re.findall(r"[a-z]+", x):
        if w in EN: cur += EN[w]; seen = True
        elif w == "hundred": cur = max(cur, 1) * 100; seen = True
        elif w in MULT: tot += max(cur, 1) * MULT[w]; cur = 0; seen = True
    return tot + cur if seen else None

def match(x, pool=None, city=False):
    """Contacts best matching the spoken name (exact word 2 pts, prefix 1 pt); optional city narrowing."""
    pool = pool if pool is not None else CONTACTS
    mob = re.search(r"\b\d{10}\b", x)
    if mob: return [c for c in pool if c["mobile"] == mob.group()]
    def run(q):
        best, out = 0, []
        for c in pool:
            tk = c["tok"] + (c["ctok"] if city else [])
            s = sum(2 if w in tk else 1 if len(w) >= 4 and any(t.startswith(w) for t in tk) else 0 for w in q)
            if s > best: best, out = s, [c]
            elif s and s == best: out.append(c)
        return out
    q = qtok(x)
    if not q: return []
    out = run(q)
    if not out:                                           # tolerate small mishearings
        vocab = {t for c in pool for t in c["tok"]}; q2 = []
        for w in q: q2 += difflib.get_close_matches(w, vocab, 1, 0.8)
        out = run(q2) if q2 else []
    return out

def desc(c, l): 
    return f"{c['name']}, {c['city']}, മൊബൈൽ {c['mobile'][-4:]}-ൽ അവസാനിക്കുന്നു" if l == "ml" else f"{c['name']}, {c['city']}, mobile ending {c['mobile'][-4:]}"

# ---------- payment engine ----------
def prepare_transfer(P, contact_id, amt):
    """Validate and create a PENDING transfer. No balance changes."""
    with closing(db()) as c:
        a = c.execute("select * from accounts where id=? and owner_mobile=? and active=1", (P["primary_account"], P["mobile"])).fetchone()
        ct = c.execute("select ct.*, ac.active ac_on from contacts ct join accounts ac on ac.id=ct.account_id where ct.id=?", (contact_id,)).fetchone()
        if not a: return "noacct", None
        if not ct or not ct["active"] or not ct["ac_on"]: return "notfound", None
        if not isinstance(amt, int) or amt <= 0: return "badamt", None
        if amt > PER_TXN: return "over", None
        if a["balance"] < amt: return "nobal", None
        used = c.execute("""select coalesce(sum(t.amount),0) from transfers t join accounts s on s.id=t.from_account
            where s.owner_mobile=? and t.status='success' and t.created>=?""", (P["mobile"], day0())).fetchone()[0]
        if used + amt > PER_DAY: return "daylim", None
        pid = uuid.uuid4().hex
        c.execute("insert into pending_transfers values(?,?,?,?,?,?,?,?,?,?)", (pid, P["id"], a["id"], ct["id"], ct["account_id"], amt, "pending", uuid.uuid4().hex, now() + EXPIRY, now()))
        audit(c, P["id"], "prepare", f"{pid} {amt}")
    return None, {"id": pid, "amount": amt, "to": ct["name"], "acct": a["label"]}

def cancel_pending(pid):
    if pid:
        with closing(db()) as c: c.execute("update pending_transfers set status='cancelled' where id=? and status='pending'", (pid,))

def confirm_transfer(P, pend_id, pin):
    """PIN check + revalidation + atomic double-entry execution. Safe to call twice (idempotent)."""
    c = db()
    try:
        c.execute("begin immediate")
        p = c.execute("select * from profiles where id=?", (P["id"],)).fetchone()
        pend = c.execute("select * from pending_transfers where id=? and profile_id=?", (pend_id, P["id"])).fetchone()
        if not pend: c.execute("rollback"); return {"key": "missing"}
        if pend["status"] == "success": c.execute("rollback"); return {"key": "success", "pend": dict(pend), "dup": True}
        if p["locked_until"] > now(): c.execute("rollback"); return {"key": "locked"}
        if not hmac.compare_digest(hpin(pin, p["pin_salt"]), p["pin_hash"]):
            fails, lock = p["pin_fails"] + 1, 0
            if fails >= MAX_TRIES: fails, lock = 0, now() + LOCK_SECS
            c.execute("update profiles set pin_fails=?, locked_until=? where id=?", (fails, lock, P["id"]))
            audit(c, P["id"], "bad_pin", pend_id); c.execute("commit")
            return {"key": "locked"} if lock else {"key": "badpin", "left": MAX_TRIES - fails}
        c.execute("update profiles set pin_fails=0 where id=?", (P["id"],))
        def end(status, key): c.execute("update pending_transfers set status=? where id=?", (status, pend_id)); c.execute("commit"); return {"key": key}
        if pend["status"] != "pending": c.execute("commit"); return {"key": "cancelled" if pend["status"] == "cancelled" else "expired"}
        if now() > pend["expires_at"]: return end("expired", "expired")
        a = c.execute("select * from accounts where id=? and owner_mobile=? and active=1", (pend["from_account"], P["mobile"])).fetchone()
        b = c.execute("select * from accounts where id=? and active=1", (pend["to_account"],)).fetchone()
        if not a or not b: return end("failed", "notfound")
        if a["balance"] < pend["amount"]: return end("failed", "nobal")
        used = c.execute("""select coalesce(sum(t.amount),0) from transfers t join accounts s on s.id=t.from_account
            where s.owner_mobile=? and t.status='success' and t.created>=?""", (P["mobile"], day0())).fetchone()[0]
        if used + pend["amount"] > PER_DAY: return end("failed", "daylim")
        tid = uuid.uuid4().hex
        c.execute("update accounts set balance=balance-? where id=?", (pend["amount"], a["id"]))
        c.execute("update accounts set balance=balance+? where id=?", (pend["amount"], b["id"]))
        c.execute("insert into transfers values(?,?,?,?,?,?,?)", (tid, pend_id, a["id"], b["id"], pend["amount"], "success", now()))
        c.execute("insert into ledger_entries(transfer_id,account_id,delta) values(?,?,?)", (tid, a["id"], -pend["amount"]))
        c.execute("insert into ledger_entries(transfer_id,account_id,delta) values(?,?,?)", (tid, b["id"], pend["amount"]))
        c.execute("update pending_transfers set status='success' where id=?", (pend_id,))
        c.execute("insert or ignore into beneficiaries values(?,?,?)", (P["id"], pend["contact_id"], now()))
        audit(c, P["id"], "execute", tid); c.execute("commit")
        return {"key": "success", "pend": dict(pend), "transfer_id": tid}
    except Exception as e:
        try: c.execute("rollback")
        except Exception: pass
        return {"key": "failed_internal", "err": str(e)}
    finally: c.close()

def my_balance(P):
    with closing(db()) as c: return c.execute("select label,balance from accounts where id=?", (P["primary_account"],)).fetchone()
def result_say(P, r, l):
    k = r["key"]
    if k == "success":
        p = r["pend"]
        with closing(db()) as c: n = c.execute("select name from contacts where id=?", (p["contact_id"],)).fetchone()["name"]
        return t("success", l, a=f"{p['amount']:,}", n=n, b=f"{my_balance(P)['balance']:,}")
    if k == "badpin": return t("badpin", l, k=r["left"])
    if k in ("over", "daylim"): return t("failed", l, r=t(k, l, lim=PER_TXN if k == "over" else PER_DAY))
    if k in ("nobal", "notfound", "badamt", "noacct"): return t("failed", l, r=t(k, l))
    if k in ("locked", "expired", "cancelled", "missing"): return t(k, l)
    return t2("failed", l, lambda L: {"r": "a system error. Nothing was sent." if L == "en" else "സിസ്റ്റം പിശക്. പണം അയച്ചില്ല."})
def history(P, l, n=3, status_only=False):
    with closing(db()) as c:
        rows = c.execute("""select p.amount, p.status, ct.name from pending_transfers p join contacts ct on ct.id=p.contact_id
            where p.profile_id=? and (p.status!='pending' or p.expires_at>?) order by p.created desc limit ?""", (P["id"], now(), n)).fetchall()
    if not rows: return t("nostatus" if False else "nohist", l)
    word = {"success": ("successful", "വിജയിച്ചു"), "cancelled": ("cancelled", "റദ്ദാക്കി"), "failed": ("failed", "പരാജയപ്പെട്ടു"),
            "expired": ("expired", "കാലഹരണപ്പെട്ടു"), "pending": ("waiting for PIN", "പിൻ കാത്തിരിക്കുന്നു")}
    w = lambda s, L: word[s][1 if L == "ml" else 0]
    if status_only: r = rows[0]; return t2("status", l, lambda L: {"a": r["amount"], "n": r["name"], "s": w(r["status"], L)})
    return t2("hist", l, lambda L: {"i": "; ".join((f"{r['name']}-ന് {r['amount']} രൂപ, {w(r['status'], L)}" if L == "ml" else
                                                   f"{r['amount']} rupees to {r['name']}, {w(r['status'], L)}") for r in rows)})

# ---------- the conversation ----------
def new_sess(P): return dict(state="IDLE", lang=P["lang"], fails=0, menu=False, pool=[], cands=[], contact=None, amt=None, pend=None, last="")
def reset_flow(s): cancel_pending(s["pend"]); s.update(state="IDLE", pool=[], cands=[], contact=None, amt=None, pend=None)

def resolve(s, found, amt):
    l = s["lang"]; s["amt"] = amt
    if not found: s.update(state="IDLE"); return t("notfound", l)
    if len(found) == 1:
        s.update(state="VERIFY", contact=found[0], pool=[], cands=[]); c = found[0]
        return t("found", l, n=c["name"], c=c["city"], l=c["mobile"][-4:])
    if len(found) <= 3:
        s.update(state="PICK", cands=found, pool=found)
        return t2("pick", l, lambda L: {"o": "; ".join(f"{i+1}: {desc(c, L)}" for i, c in enumerate(found))})
    s.update(state="NARROW", pool=found[:200]); return t("narrow", l, k=len(found))

def make_pending(s, P, c, amt):
    err, pend = prepare_transfer(P, c["id"], amt)
    if err: reset_flow(s); return t("failed", s["lang"], r=t(err, s["lang"], lim=PER_TXN if err == "over" else PER_DAY))
    s.update(state="PIN", contact=c, amt=amt, pend=pend["id"], pool=[], cands=[])
    return t("confirm_pay", s["lang"], a=f"{amt:,}", acct=pend["acct"], n=c["name"])

def step(s, P, text, conf):
    l = s["lang"] = P["lang"]; text = mlfix((text or "").strip())
    yesno_word = s["state"] in ("VERIFY", "HELP_CONFIRM") and set(toks(text.lower())) & (YES | NO)
    if not text or (conf < 0.6 and not (yesno_word and conf >= 0.3)):   # noise or silence; a short "yes" often scores low
        s["fails"] += 1
        if s["fails"] >= 2: s["menu"] = True; return t("numbers", l)
        return t("noheard", l)
    s["fails"] = 0; low = text.lower(); w = set(toks(low))
    sw = re.search(r"malayalam|മലയാളം", low), re.search(r"english|ഇംഗ്ലീഷ്", low)
    if (sw[0] or sw[1]) and has(low, LANGW):                       # explicit: "change language to Malayalam"
        P["lang"] = s["lang"] = "ml" if sw[0] else "en"
        if P["speak"] != "mixed": P["speak"] = P["lang"]        # one language: Vaani now also listens in it
        with closing(db()) as c: c.execute("update profiles set lang=?, speak=? where id=?", (P["lang"], P["speak"], P["id"]))
        return t("lang_ml" if sw[0] else "lang_en", P["lang"])
    if (sw[0] or sw[1]) and len(w) <= 3:                           # just a language name: keep the language chosen at sign-up
        return t2("lang_keep", l, lambda L: {"ln": "മലയാളം" if L == "ml" else "English"})
    if has(low, SCAM): reset_flow(s); return t("scam", l)
    if has(low, CANCEL): reset_flow(s); return t("cancelled", l)
    if has(low, REPEAT) and s["last"]: return s["last"]
    st = s["state"]
    if st == "PIN":
        a = amount(low)
        if a and a != s["amt"] and not re.fullmatch(r"[\d\s,]+", low.strip()):   # a bare number could be a spoken PIN
            cancel_pending(s["pend"]); return make_pending(s, P, s["contact"], a)
        return t("pinvoice", l)                                   # PIN is never taken by voice
    if st == "VERIFY":
        if sends(low):                                            # "send 100 to Priya" while confirming Ashok: start again
            found = match(text)
            if found and s["contact"]["id"] not in {c["id"] for c in found}: reset_flow(s); return resolve(s, found, amount(low))
        yes, no = bool(w & YES) or sends(low), bool(w & NO)
        if yes and no: return t("yesno", l)                       # "it's not him", or Vaani's own voice picked up: ask again
        if yes:
            a = s["amt"] or (amount(low) if re.search(r"\d", low) else None)   # "yes, 500"
            return make_pending(s, P, s["contact"], a) if a else (s.update(state="ASK_AMOUNT") or t("askamt", l, n=s["contact"]["name"]))
        if no: reset_flow(s); return t("cancelled", l)
        return t("yesno", l)
    if st == "ASK_AMOUNT":
        a = amount(low)
        return make_pending(s, P, s["contact"], a) if a else t("askamt", l, n=s["contact"]["name"])
    if st in ("PICK", "NARROW"):
        if st == "PICK":
            for i, o in enumerate(ORD[:len(s["cands"])]):
                if w & o: return resolve(s, [s["cands"][i]], s["amt"])
        d4 = re.search(r"\b\d{4}\b", low)
        if d4: f = [c for c in s["pool"] if c["mobile"].endswith(d4.group())]
        else: f = match(text, s["pool"], city=True)
        if not f: return t("narrow", l, k=len(s["pool"])) if st == "NARROW" else t2("pick", l, lambda L: {"o": "; ".join(f"{i+1}: {desc(c, L)}" for i, c in enumerate(s["cands"]))})
        return resolve(s, f, s["amt"])
    if st == "HELP_CONFIRM":
        if w & YES and not w & NO: s["state"] = "IDLE"; return t("emerg_call", l, n=P["emerg_name"])
        if w & NO and not w & YES: reset_flow(s); return t("cancelled", l)
        return t("yesno", l)
    if st in ("IDLE", "ASK_PAYEE") and has(low, BYE) and len(w) <= 5:   # "thank you", "bye": the page goes back to waiting for "Hey Vaani"
        reset_flow(s); s["bye"] = True; return t("bye", l)
    sending = sends(low)
    if s["menu"] and not (sending or has(low, BAL + HIST)):       # numbered menu after repeated noise
        s["menu"] = False
        if w & ORD[0]: return t("bal", l, acct=my_balance(P)["label"], a=f"{my_balance(P)['balance']:,}")
        if w & ORD[1]: s["state"] = "ASK_PAYEE"; return t("askpayee", l)
        if w & ORD[2]: return history(P, l)
    s["menu"] = False
    if st == "ASK_PAYEE": return resolve(s, match(text), s["amt"])
    if has(low, EMERG) or (has(low, HELP) and not sending):
        if not P["emerg_name"]: return t("emerg_none", l)
        s["state"] = "HELP_CONFIRM"; return t("emerg_ask", l, n=P["emerg_name"])
    if has(low, STATUS): return history(P, l, status_only=True)
    if has(low, HIST): return history(P, l)
    if sending:                                                   # before balance: "500 paisa ayakkanam" is a payment
        found = match(text)
        if not found:
            if re.search(r"\bto\b|kku|ക്ക്|inu|ന്", low) or qtok(text): return t("notfound", l)
            s.update(state="ASK_PAYEE", amt=amount(low)); return t("askpayee", l)
        return resolve(s, found, amount(low))
    if has(low, BAL): b = my_balance(P); return t("bal", l, acct=b["label"], a=f"{b['balance']:,}")
    if has(low, FIND):
        found = match(text)
        if not found: return t("notfound", l)
        if len(found) > 3: s["pool"] = found[:200]; return t("narrow", l, k=len(found))
        return t2("contacts", l, lambda L: {"o": "; ".join(desc(c, L) for c in found)})
    return t("unknown", l)

# ---------- API ----------
class Mob(BaseModel): mobile: str
class Verify(BaseModel): mobile: str; otp: str
class Reg(BaseModel):
    name: str; lang: str = "en"; speak: str = "mixed"; rate: float = 1.0; primary_account: str; pin: str; emerg_name: Optional[str] = None; emerg_mobile: Optional[str] = None
class Settings(BaseModel): lang: Optional[str] = None; speak: Optional[str] = None; rate: Optional[float] = None
class Say(BaseModel): text: str; lang: str = "en"; rate: float = 1.0
class Turn(BaseModel): text: str = ""; confidence: float = 1.0; start: bool = False; first: bool = False
class Prep(BaseModel): contact_id: int; amount: int
class Conf(BaseModel): pending_id: str; pin: str
class Canc(BaseModel): pending_id: str

def who(tok, need_profile=True):
    u = token_mobile(tok)
    if not u: raise HTTPException(401, "Please log in again.")
    ensure_accounts(u)                                     # this server copy may not have made this number's demo accounts yet
    with closing(db()) as c: p = c.execute("select * from profiles where mobile=?", (u,)).fetchone()
    if need_profile and not p: raise HTTPException(403, "Please finish registration first.")
    return u, (dict(p) if p else None)
def sess(P): 
    s = S.get(P["id"])
    if not s: s = S[P["id"]] = new_sess(P)
    return s
def accts(mobile):
    with closing(db()) as c: return [{"id": r["id"], "label": r["label"], "masked": mask(r["acct_no"]), "balance": r["balance"]} for r in c.execute("select * from accounts where owner_mobile=? order by id", (mobile,))]
def out(s, P, msg, **extra):
    en = EN_OF.get(msg) or (s.get("last_en") if msg == s.get("last") else None)   # "repeat" says the last reply again
    s["last"], s["last_en"] = msg, en; b = my_balance(P)
    pend = None
    if s["pend"]: pend = {"id": s["pend"], "amount": s["amt"], "to": s["contact"]["name"]}
    return {"say": msg, "say_en": en, "lang": s["lang"], "state": s["state"], "balance": b["balance"], "account": b["label"], "pending": pend,
            "needs_pin": s["state"] == "PIN", "end": s.pop("bye", False), "carry": export_state(P["mobile"]), **extra}

def valid_mobile(m): return bool(re.fullmatch(r"\d{10}", m or ""))
API_LOCK = asyncio.Lock()      # one API request at a time per server copy, so SQLite never sees two writers at once
SLOW_OR_STATELESS = {"/api/stt", "/api/tts", "/api/health", "/api/engines"}   # speech calls can take seconds: not queued
@app.middleware("http")
async def carry_state(request: Request, call_next):   # load the state the browser carries before answering (see export_state)
    path = request.url.path
    if not path.startswith("/api/") or path in SLOW_OR_STATELESS: return await call_next(request)
    async with API_LOCK:
        EN_OF.clear()
        st = request.headers.get("x-carry")
        if st and path != "/api/reset": import_state(st)
        return await call_next(request)
@app.post("/api/auth/otp")
def otp(b: Mob):
    if not valid_mobile(b.mobile): raise HTTPException(400, "Please enter a 10-digit mobile number.")
    ensure_accounts(b.mobile)
    return {"sent": True, "note": "TEST MODE: no SMS is sent. The demo code is 1234."}
@app.post("/api/auth/verify")
def verify(b: Verify):
    if not valid_mobile(b.mobile) or b.otp != OTP:
        with closing(db()) as c: audit(c, None, "otp_fail", b.mobile)
        raise HTTPException(400, "That code is not correct. The demo code is 1234.")
    ensure_accounts(b.mobile)
    tok = make_token(b.mobile)
    with closing(db()) as c: p = c.execute("select name,lang,speak,rate from profiles where mobile=?", (b.mobile,)).fetchone()
    return {"token": tok, "registered": bool(p), "name": p["name"] if p else (DEMO[b.mobile][0] if b.mobile in DEMO else ""),
            "lang": p["lang"] if p else None, "speak": p["speak"] if p else None, "rate": p["rate"] if p else None, "accounts": accts(b.mobile),
            "carry": export_state(b.mobile)}
@app.post("/api/profile/register")
def register(b: Reg, x_token: str = Header(None)):
    mob, p = who(x_token, need_profile=False)
    if p: raise HTTPException(409, "Already registered. Please log in.")
    if not re.fullmatch(r"\d{4}", b.pin): raise HTTPException(400, "PIN must be 4 digits.")
    if b.lang not in ("en", "ml") or b.speak not in ("en", "ml", "mixed") or not b.name.strip(): raise HTTPException(400, "Name and languages are required.")
    if b.primary_account not in [a["id"] for a in accts(mob)]: raise HTTPException(400, "Choose one of your demo accounts.")
    rate = min(1.6, max(0.6, b.rate)); salt, pid = os.urandom(16), uuid.uuid4().hex
    lang = b.speak if b.speak in ("en", "ml") else b.lang     # Vaani replies in the language you speak
    with closing(db()) as c:
        c.execute("insert into profiles(id,mobile,name,lang,pin_salt,pin_hash,primary_account,emerg_name,emerg_mobile,created,speak,rate) values(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (pid, mob, b.name.strip(), lang, salt, hpin(b.pin, salt), b.primary_account, (b.emerg_name or "").strip() or None, (b.emerg_mobile or "").strip() or None, now(), b.speak, rate))
        audit(c, pid, "register", mob)
    return {"ok": True, "name": b.name.strip(), "lang": lang, "speak": b.speak, "rate": rate, "carry": export_state(mob)}
@app.post("/api/profile/settings")
def settings(b: Settings, x_token: str = Header(None)):
    _, P = who(x_token)
    lang, speak, rate = b.lang or P["lang"], b.speak or P["speak"], P["rate"] if b.rate is None else min(1.6, max(0.6, b.rate))
    if lang not in ("en", "ml") or speak not in ("en", "ml", "mixed"): raise HTTPException(400, "Unknown language choice.")
    if speak in ("en", "ml"): lang = speak                    # Vaani replies in the language you speak
    with closing(db()) as c: c.execute("update profiles set lang=?, speak=?, rate=? where id=?", (lang, speak, rate, P["id"])); audit(c, P["id"], "settings", f"{lang} {speak} {rate}")
    return {"lang": lang, "speak": speak, "rate": rate, "carry": export_state(P["mobile"])}
@app.get("/api/me")
def me(x_token: str = Header(None)):
    mob, P = who(x_token); b = my_balance(P)
    return {"name": P["name"], "lang": P["lang"], "speak": P["speak"], "rate": P["rate"], "balance": b["balance"], "account": b["label"], "accounts": accts(mob),
            "limits": {"per_payment": PER_TXN, "per_day": PER_DAY}, "engines": engines()}
@app.get("/api/contacts/search")
def search(q: str, x_token: str = Header(None)):
    who(x_token); f = match(q)
    return {"count": len(f), "results": [{"id": c["id"], "name": c["name"], "category": c["category"], "city": c["city"], "last4": c["mobile"][-4:]} for c in f[:8]]}
@app.post("/api/turn")
def turn(b: Turn, x_token: str = Header(None)):
    _, P = who(x_token); s = sess(P); s["lang"] = P["lang"]
    return out(s, P, t("welcome_new" if b.first else "welcome_back", s["lang"], n=P["name"].split()[0]) if b.start else step(s, P, b.text, b.confidence))
@app.post("/api/pay/prepare")                         # manual (non-voice) path uses the same engine
def pay_prepare(b: Prep, x_token: str = Header(None)):
    _, P = who(x_token); s = sess(P); reset_flow(s)
    with closing(db()) as c: ct = c.execute("select * from contacts where id=?", (b.contact_id,)).fetchone()
    if not ct: return out(s, P, t("notfound", P["lang"]))
    return out(s, P, make_pending(s, P, dict(ct), b.amount))
@app.post("/api/pay/confirm")
def pay_confirm(b: Conf, x_token: str = Header(None)):
    _, P = who(x_token); s = sess(P); r = confirm_transfer(P, b.pending_id, b.pin); l = P["lang"]
    if r["key"] != "badpin": s.update(state="IDLE", pend=None, contact=None, amt=None)
    return out(s, P, result_say(P, r, l), ok=r["key"] == "success", result=r["key"])
@app.post("/api/pay/cancel")
def pay_cancel(b: Canc, x_token: str = Header(None)):
    _, P = who(x_token); s = sess(P); cancel_pending(b.pending_id); reset_flow(s)
    return out(s, P, t("cancelled", P["lang"]))
@app.get("/api/pay/status")                           # use after a network failure BEFORE retrying
def pay_status(pending_id: str, x_token: str = Header(None)):
    _, P = who(x_token)
    with closing(db()) as c: p = c.execute("select status, amount from pending_transfers where id=? and profile_id=?", (pending_id, P["id"])).fetchone()
    if not p: return {"status": "missing", "say": t("missing", P["lang"])}
    say = history(P, P["lang"], status_only=True)
    return {"status": p["status"], "say": say, "say_en": EN_OF.get(say)}
@app.get("/api/history")
def hist(x_token: str = Header(None)):
    _, P = who(x_token)
    with closing(db()) as c:
        rows = c.execute("""select p.id, p.amount, p.status, ct.name, p.created from pending_transfers p join contacts ct on ct.id=p.contact_id
            where p.profile_id=? and p.status!='pending' order by p.created desc limit 10""", (P["id"],)).fetchall()
    return {"items": [dict(r) for r in rows], "say": history(P, P["lang"])}
# ---------- speech: OpenAI Whisper (speech to text) and OpenAI voice (text to speech), keys stay on the server ----------
OPENAI_URL = "https://api.openai.com/v1"
HALLUCINATIONS = {"thank you", "thanks for watching", "you", "bye"}       # Whisper sometimes invents these from silence
def has_key(): return bool(os.environ.get("OPENAI_API_KEY", "").strip())
def engines():
    return {"stt": has_key(), "tts": has_key(), "stt_model": os.environ.get("VAANI_STT_MODEL", "whisper-1"), "tts_model": os.environ.get("VAANI_TTS_MODEL", "tts-1"),
            "note": "" if has_key() else "Whisper key not set: using the browser's built-in speech. Set OPENAI_API_KEY to turn Whisper on."}
async def openai_call(path, **kw):
    import httpx
    async with httpx.AsyncClient(timeout=30) as cl:
        return await cl.post(OPENAI_URL + path, headers={"Authorization": "Bearer " + os.environ.get("OPENAI_API_KEY", "").strip()}, **kw)
def stt_prompt():   # nudges Whisper toward the words Vaani expects: banking words, names, Manglish
    return ("Vaani banking. Balance, send rupees, recent transactions. Priya-kku 500 rupees ayakkanam. Ente balance ethra aanu? Yes, no, cancel. "
            + ", ".join(FIRST[:24]) + ".")
@app.get("/api/engines")
def engines_ep(): return engines()
@app.get("/api/health")
def health(): return {"ok": True}
@app.post("/api/stt")
async def stt(request: Request, lang: str = "auto", x_token: str = Header(None)):
    who(x_token, need_profile=False)
    if not has_key(): return JSONResponse({"detail": "Whisper key not set", "fallback": "browser"}, status_code=503)
    audio = await request.body()
    if len(audio) < 800: return {"text": "", "engine": "whisper"}
    if len(audio) > 8_000_000: raise HTTPException(413, "That recording is too long.")
    ctype = request.headers.get("content-type", "audio/webm").split(";")[0]
    ext = {"audio/webm": "webm", "audio/mp4": "mp4", "audio/ogg": "ogg", "audio/wav": "wav", "audio/mpeg": "mp3"}.get(ctype, "webm")
    data = {"model": os.environ.get("VAANI_STT_MODEL", "whisper-1"), "response_format": "json", "temperature": "0", "prompt": stt_prompt()}
    if lang in ("ml", "en"): data["language"] = lang                  # "mixed" speakers: let Whisper detect the language
    try: r = await openai_call("/audio/transcriptions", data=data, files={"file": ("speech." + ext, audio, ctype)})
    except Exception: return JSONResponse({"detail": "Speech service unreachable", "fallback": "browser"}, status_code=502)
    if r.status_code != 200: return JSONResponse({"detail": f"Speech service error ({r.status_code})", "fallback": "browser"}, status_code=502)
    text = (r.json().get("text") or "").strip()
    if text.lower().strip(" .!") in HALLUCINATIONS: text = ""
    return {"text": text, "engine": "whisper"}
@app.post("/api/tts")
async def tts(b: Say, x_token: str = Header(None)):
    who(x_token, need_profile=False)
    if not has_key(): return JSONResponse({"detail": "Voice key not set", "fallback": "browser"}, status_code=503)
    payload = {"model": os.environ.get("VAANI_TTS_MODEL", "tts-1"), "voice": os.environ.get("VAANI_TTS_VOICE", "nova"), "input": b.text.strip()[:600],
               "response_format": "mp3", "speed": min(1.6, max(0.6, b.rate))}
    try: r = await openai_call("/audio/speech", json=payload)
    except Exception: return JSONResponse({"detail": "Voice service unreachable", "fallback": "browser"}, status_code=502)
    if r.status_code != 200: return JSONResponse({"detail": f"Voice service error ({r.status_code})", "fallback": "browser"}, status_code=502)
    return Response(r.content, media_type="audio/mpeg")
@app.post("/api/reset")                               # wipes all demo data: off unless VAANI_ALLOW_RESET=1 (the tests set it)
def reset():
    if os.environ.get("VAANI_ALLOW_RESET") != "1": raise HTTPException(403, "Reset is turned off. Set VAANI_ALLOW_RESET=1 to allow it.")
    init(reset=True); S.clear(); return {"ok": True}
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")   # also makes hosts like Vercel bundle the folder
@app.get("/")
def index(): return FileResponse(BASE / "static" / "index.html")
