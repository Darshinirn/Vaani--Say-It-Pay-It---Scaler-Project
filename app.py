"""Vaani v3: voice-first banking assistant prototype. TEST MONEY ONLY.

Speech is recognised by OpenAI Whisper when OPENAI_API_KEY is set (server side only), otherwise by the browser.
Understanding is rule-based in both cases (no LLM). Every financial change goes through
prepare_transfer -> confirm_transfer (PIN or fingerprint, revalidation, UPI rail, atomic double-entry, idempotent).
Money moves through a UPI rail (upi.py): Vaani's own UPI sandbox by default, Cashfree's sandbox with keys, a bank later.
The payer's accounts and balance come from a PayerBank (upi.py): Vaani's test bank here, the real bank through NPCI later.
Sign-in codes come from an OtpSender (otp.py): the on-screen demo code here, an SMS provider later.
Tables mirror the planned Supabase schema; this prototype runs on SQLite.
"""
import asyncio, base64, difflib, hashlib, hmac, json, os, random, re, secrets, sqlite3, time, uuid, zlib
from contextlib import closing
from pathlib import Path
from typing import List, Optional
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import contextvars
import otp, upi, claude_ai

BASE = Path(__file__).parent
# Vercel only allows writing to /tmp (and each Vercel instance has its own copy, so demo data can reset there).
DB = os.environ.get("VAANI_DB") or ("/tmp/vaani.db" if os.environ.get("VERCEL") else "vaani.db")
PER_TXN, PER_DAY, EXPIRY, MAX_TRIES, LOCK_SECS = 5000, 10000, 300, 3, 300
app = FastAPI(title="Vaani (test money only)")
OTP_SENDER = otp.make_otp()                    # sign-in codes: the demo code 1234 until an SMS provider is set up (otp.py)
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
create table if not exists contacts(id integer primary key, name text, category text, city text, mobile text,
  account_id text references accounts(id), active integer default 1, owner text);
create index if not exists ix_contact_owner on contacts(owner);
create table if not exists passkeys(cred_id text primary key, mobile text, pubkey text, alg integer, sign_count integer default 0, created real);
create table if not exists beneficiaries(profile_id text references profiles(id), contact_id integer references contacts(id),
  verified_at real, primary key(profile_id, contact_id));
create table if not exists pending_transfers(id text primary key, profile_id text references profiles(id), from_account text references accounts(id),
  contact_id integer references contacts(id), to_account text references accounts(id), amount integer check(amount>0),
  status text, idem_key text unique, expires_at real, created real);
create table if not exists transfers(id text primary key, pending_id text unique references pending_transfers(id),
  from_account text, to_account text, amount integer, status text, created real, rrn text);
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
        c.execute("insert into contacts(id,name,category,city,mobile,account_id,active) values(?,?,?,?,?,?,1)", (i, n, cat, ci, m, f"c{i}"))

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

class TestBank(upi.PayerBank):
    """The payer's bank for test money: every 10-digit number gets two or three fictional accounts (ensure_accounts),
    kept with their balances in Vaani's database. A real bank takes its place through upi.NPCIUPI."""
    NAME = "Vaani Sandbox Bank"
    def accounts(self, mobile):
        ensure_accounts(mobile)
        with closing(db()) as c:
            return [upi.BankAccount(r["id"], r["label"], mask(r["acct_no"]), self.NAME, r["balance"])
                    for r in c.execute("select * from accounts where owner_mobile=? order by id", (mobile,))]
    def balance(self, mobile, account, cred=""):
        with closing(db()) as c: r = c.execute("select balance from accounts where id=? and owner_mobile=?", (account, mobile)).fetchone()
        return r["balance"] if r else None
TEST_BANK = TestBank()
def bank(): return TEST_BANK if RAIL.money_in_vaani else RAIL      # who holds the payer's money: Vaani's test bank, or the real one

CONTACTS, CBY, MINE, DIR_MOB = [], {}, {}, {}      # the demo directory, every contact by id, each user's own contacts, directory by mobile
UPI_CAT = "UPI payee"                              # a number looked up on UPI and paid; saved with the user's contacts
def contact(r):
    d = dict(r); d["mine"] = bool(d.get("owner")); d["tok"] = re.findall(r"[a-z]+", d["name"].lower())
    d["ctok"] = [d["city"].lower()] if d["city"] else []; d["keys"] = [pkey(w) for w in words_of(d["name"])]
    return d
def load_contacts():
    CONTACTS.clear(); CBY.clear(); MINE.clear(); DIR_MOB.clear()
    with closing(db()) as c:
        for r in c.execute("select * from contacts where active=1 or owner is not null"):
            d = contact(r); CBY[d["id"]] = d
            if d["active"]: (MINE.setdefault(d["owner"], []) if d["mine"] else CONTACTS).append(d)
            if d["active"] and not d["mine"]: DIR_MOB[d["mobile"]] = d
def load_mine(owner):
    with closing(db()) as c: rows = [contact(r) for r in c.execute("select * from contacts where owner=? order by name", (owner,))]
    for d in rows: CBY[d["id"]] = d
    MINE[owner] = [d for d in rows if d["active"]]
MAX_MINE = 50                                      # phone contacts per user: they travel with each request on hosts like Vercel
def phone10(t):   # "+91 98470 12345", "098470 12345" -> "9847012345"; "" if it is not an Indian mobile number
    d = re.sub(r"\D", "", t or "")
    d = d[2:] if len(d) == 12 and d.startswith("91") else d[1:] if len(d) == 11 and d.startswith("0") else d
    return d if re.fullmatch(r"[6-9]\d{9}", d) else ""
def mine_id(owner, mob): return 10**12 + int(hashlib.sha256(f"{owner}:{mob}".encode()).hexdigest()[:12], 16) % 10**12   # same id on every server copy
def upsert_contact(c, owner, cid, name, mob, active=1, category="Phone contact"):
    """One of the user's phone contacts, with a receiving account (test money) so it can be paid like any other contact."""
    c.execute("""insert into accounts(id,kind,owner_mobile,holder,label,acct_no,balance,active) values(?,?,?,?,?,?,?,1)
                 on conflict(id) do update set holder=excluded.holder""", (f"m{cid}", "receiving", None, name, "Receiving", f"8{cid}", 0))
    c.execute("""insert into contacts(id,name,category,city,mobile,account_id,active,owner) values(?,?,?,?,?,?,?,?)
                 on conflict(id) do update set name=excluded.name, mobile=excluded.mobile, active=excluded.active, category=excluded.category""",
              (cid, name, category, "", mob, f"m{cid}", active, owner))
def migrate(c):   # databases made before phone contacts: the same contacts table, with an owner and no unique mobile number
    cols = [r[1] for r in c.execute("pragma table_info(contacts)")]
    if cols and "owner" not in cols:
        c.execute("pragma foreign_keys=off")
        c.executescript("""begin;
          create table contacts_new(id integer primary key, name text, category text, city text, mobile text,
            account_id text references accounts(id), active integer default 1, owner text);
          insert into contacts_new(id,name,category,city,mobile,account_id,active) select id,name,category,city,mobile,account_id,active from contacts;
          drop table contacts; alter table contacts_new rename to contacts; commit;""")
        c.execute("pragma foreign_keys=on")
    tcols = [r[1] for r in c.execute("pragma table_info(transfers)")]
    if tcols and "rrn" not in tcols: c.execute("alter table transfers add column rrn text")   # databases made before UPI references
def init(reset=False):
    if reset:
        for f in (DB, DB + "-wal", DB + "-shm"):
            if os.path.exists(f): os.remove(f)
    with closing(db()) as c:
        c.execute("pragma journal_mode=wal")                  # reads and writes from parallel requests do not block each other
        migrate(c)
        c.executescript(SCHEMA)
        if not c.execute("select 1 from accounts").fetchone():    # one transaction: ~2,000 rows in well under a second
            c.execute("begin"); seed(c); c.execute("commit")
    load_contacts()
S = {}                                           # dialog sessions (also carried in each user's state, below)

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
TR_COLS = ["id", "pending_id", "from_account", "to_account", "amount", "status", "created", "rrn"]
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
        mine = [[r["id"], r["name"], r["mobile"], r["active"], r["category"]] for r in c.execute("select * from contacts where owner=? order by id", (mobile,))]
        keys = [[r["cred_id"], r["pubkey"], r["alg"], r["sign_count"]] for r in c.execute("select * from passkeys where mobile=? order by cred_id", (mobile,))]
    s = S.get(pid)
    sess = s and [s[k] for k in SESS_KEYS] + [s["contact"]["id"] if s["contact"] else None, [x["id"] for x in s["cands"]], [x["id"] for x in s["pool"]], s.get("want", "")]
    body = {"m": mobile, "pid": pid, "p": prof, "a": acc, "pt": pend, "t": tr, "s": sess, "c": mine, "k": keys}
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

def starting_balances(mob):   # the test balances a number's accounts were made with (seed, ensure_accounts)
    if mob in DEMO: return {f"a{mob[-1]}{k}": bal for k, (_, bal) in enumerate(DEMO[mob][1])}
    r = random.Random("vaani" + mob); labels = r.sample(ACCT_LABELS, r.choice([2, 3])); out = {}
    for k in range(len(labels)): r.randint(100000, 999999); out[f"u{mob}_{k}"] = r.randrange(3000, 60000, 50)
    return out

def forget(mob, before=None):
    """Start fresh for one mobile number: its sign-up, payments, phone contacts, fingerprint keys and history go, and its
    test balances go back to where they started. With `before` (a time), only a sign-up made before then is forgotten:
    one made after it is the fresh start. True if something was forgotten."""
    c = db()
    try:
        c.execute("begin immediate")
        p = c.execute("select id, created from profiles where mobile=?", (mob,)).fetchone()
        if before is not None and (not p or (p["created"] or 0) >= before): c.execute("rollback"); return False
        if p: wipe_profile(c, p["id"]); c.execute("delete from audit_logs where profile_id=?", (p["id"],)); S.pop(p["id"], None)
        c.execute("delete from contacts where owner=?", (mob,))
        c.execute("delete from passkeys where mobile=?", (mob,))
        c.execute("delete from user_state where mobile=?", (mob,))
        for aid, bal in starting_balances(mob).items(): c.execute("update accounts set balance=? where id=? and owner_mobile=?", (bal, aid, mob))
        c.execute("commit")
    except Exception:
        c.execute("rollback"); raise
    finally: c.close()
    load_mine(mob); return True

def cleared_marker(mob, at):
    """What the browser carries after "Clear all my data": signed, so no one can forge it. Any server copy that receives it
    and still holds a sign-up for this number made before `at` forgets it (see _import_state)."""
    data = base64.urlsafe_b64encode(zlib.compress(json.dumps({"m": mob, "cleared": at}).encode(), 9)).decode()
    return f"{data}.{sign(data)}"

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
        if "cleared" in st:                         # this person cleared all their data: forget an older copy of it here
            if re.fullmatch(r"\d{10}", str(st.get("m", ""))): forget(st["m"], before=float(st["cleared"]))
            return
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
        carried = [r[0] for r in st.get("c", [])]          # the browser's list of phone contacts is the truth (before payments refer to them)
        for row in st.get("c", []): upsert_contact(c, mobile, *row[:4], *(row[4:5] or ["Phone contact"]))
        c.execute(f"update contacts set active=0, mobile='' where owner=? and id not in ({','.join('?' * len(carried))})", [mobile] + carried)
        c.execute("delete from passkeys where mobile=?", (mobile,))
        for cred, pk, alg, cnt in st.get("k", []): c.execute("insert or replace into passkeys values(?,?,?,?,?,?)", (cred, mobile, pk, alg, cnt, now()))
        for r in st["pt"]: ins(c, "pending_transfers", PEND_COLS, r)
        for r in st["t"]:                           # each payment keeps its two ledger entries
            ins(c, "transfers", TR_COLS, (list(r) + [None] * len(TR_COLS))[:len(TR_COLS)])   # older copies carry no UPI reference
            c.execute("insert into ledger_entries(transfer_id,account_id,delta) values(?,?,?),(?,?,?)", (r[0], r[2], -r[4], r[0], r[3], r[4]))
        c.execute("insert or replace into user_state values(?,?,?)", (mobile, pid, ver))
        c.execute("commit")
    except Exception as e:
        try: c.execute("rollback")
        except Exception: pass
        if isinstance(e, sqlite3.OperationalError): raise   # busy: retry_locked tries again
        return
    finally: c.close()
    load_mine(mobile)
    s = st.get("s")
    if not s: S.pop(pid, None); return
    d = dict(zip(SESS_KEYS, s[:len(SESS_KEYS)]))
    d.update(contact=CBY.get(s[7]), cands=[CBY[i] for i in s[8] if i in CBY], pool=[CBY[i] for i in s[9] if i in CBY], want=s[10] if len(s) > 10 else "")
    S[pid] = d

def audit(c, pid, ev, detail=""): c.execute("insert into audit_logs(ts,profile_id,event,detail) values(?,?,?,?)", (now(), pid, ev, detail))
def hpin(pin, salt): return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, 100_000)
def mask(no): return "XXXXXX" + no[-4:]
def day0(): return now() - now() % 86400

# ---------- what Vaani says: English, Malayalam, Hindi ----------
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
 "found_mine": ("I found {n} in your phone contacts. The mobile number ends in {l}. Do you want to send money to this person? Say yes or no.", "നിങ്ങളുടെ ഫോൺ കോൺടാക്റ്റുകളിൽ {n} ഉണ്ട്. മൊബൈൽ നമ്പർ {l}-ൽ അവസാനിക്കുന്നു. ഈ ആൾക്ക് പണം അയക്കണോ? അതെ അല്ലെങ്കിൽ വേണ്ട എന്ന് പറയൂ."),
 "notfound_mine": ("I could not find that name in your phone contacts or in the demo directory. Nothing was prepared.", "ആ പേര് നിങ്ങളുടെ ഫോൺ കോൺടാക്റ്റുകളിലോ ഡെമോ ഡയറക്ടറിയിലോ ഇല്ല. ഒന്നും തയ്യാറാക്കിയില്ല."),
 "addc": ("To add people from your phone, tap Add from phone contacts on the screen. You choose who to add.", "ഫോണിലെ ആളുകളെ ചേർക്കാൻ സ്ക്രീനിലെ 'ഫോൺ കോൺടാക്റ്റുകളിൽ നിന്ന് ചേർക്കൂ' എന്ന ബട്ടൺ തൊടൂ. ആരെ ചേർക്കണമെന്ന് നിങ്ങൾ തീരുമാനിക്കാം."),
 "found": ("I found {n} in {c}. The registered mobile number ends in {l}. Do you want to send money to this person? Say yes or no.", "{c}-ലെ {n} കണ്ടു. രജിസ്റ്റർ ചെയ്ത മൊബൈൽ നമ്പർ {l}-ൽ അവസാനിക്കുന്നു. ഈ ആൾക്ക് പണം അയക്കണോ? അതെ അല്ലെങ്കിൽ വേണ്ട എന്ന് പറയൂ."),
 "pick": ("I found {o}. Say one, two or three.", "{o} കണ്ടു. ഒന്ന്, രണ്ട് അല്ലെങ്കിൽ മൂന്ന് എന്ന് പറയൂ."),
 "narrow": ("I found {k} contacts with that name. Please say the full name, the city or the last four digits of the mobile number.", "ആ പേരിൽ {k} കോൺടാക്റ്റുകൾ ഉണ്ട്. മുഴുവൻ പേരോ നഗരമോ മൊബൈലിന്റെ അവസാന നാല് അക്കങ്ങളോ പറയൂ."),
 "contacts": ("I found {o}.", "{o} കണ്ടു."),
 "confirm_pay": ("You are sending {a} rupees from your {acct} account to {n}. Please enter your four-digit PIN on the keypad to authorise this simulated payment.", "നിങ്ങളുടെ {acct} അക്കൗണ്ടിൽ നിന്ന് {n}-ന് {a} രൂപ അയക്കുന്നു. ഈ ഡെമോ പേയ്മെന്റ് അംഗീകരിക്കാൻ കീപാഡിൽ നാലക്ക പിൻ നൽകൂ."),
 "confirm_bio": ("You are sending {a} rupees from your {acct} account to {n}. Approve with your fingerprint or face, or type your PIN.", "നിങ്ങളുടെ {acct} അക്കൗണ്ടിൽ നിന്ന് {n}-ന് {a} രൂപ അയക്കുന്നു. വിരലടയാളമോ മുഖമോ ഉപയോഗിച്ച് അംഗീകരിക്കൂ, അല്ലെങ്കിൽ പിൻ ടൈപ്പ് ചെയ്യൂ."),
 "pinvoice": ("Please type your PIN on the keypad. Never say your PIN aloud.", "പിൻ കീപാഡിൽ ടൈപ്പ് ചെയ്യൂ. പിൻ ഒരിക്കലും ഉറക്കെ പറയരുത്."),
 "badpin": ("That PIN was not correct. Nothing was sent. You have {k} attempts left.", "പിൻ തെറ്റാണ്. പണം അയച്ചില്ല. ഇനി {k} ശ്രമങ്ങൾ ബാക്കിയുണ്ട്."),
 "locked": ("Too many wrong PINs. Payments are locked for 5 minutes. Nothing was sent.", "തെറ്റായ പിൻ ഒരുപാട് തവണ നൽകി. 5 മിനിറ്റ് പേയ്മെന്റുകൾ ലോക്ക് ചെയ്തു. പണം അയച്ചില്ല."),
 "expired": ("That payment request expired. Nothing was sent. Please start again.", "ആ പേയ്മെന്റ് അഭ്യർത്ഥനയുടെ സമയം കഴിഞ്ഞു. പണം അയച്ചില്ല. വീണ്ടും തുടങ്ങൂ."),
 "success": ("Your payment of {a} rupees to {n} was successful. Your remaining balance is {b} rupees.", "{n}-ന് {a} രൂപ വിജയകരമായി അയച്ചു. നിങ്ങളുടെ ബാക്കി ബാലൻസ് {b} രൂപ."),
 "upi_num": ("Number ending {l} is on UPI as {u}{c}. Do you want to send money to {u}? Say yes or no.",
             "{l}-ൽ അവസാനിക്കുന്ന നമ്പർ യുപിഐയിൽ {u}{c} എന്ന പേരിലാണ്. {u}-ന് പണം അയക്കണോ? അതെ അല്ലെങ്കിൽ വേണ്ട എന്ന് പറയൂ."),
 "upi_mine": ("I found {n} in your phone contacts. On UPI, number ending {l} is registered to {u}. Do you want to send money to {u}? Say yes or no.",
              "നിങ്ങളുടെ ഫോൺ കോൺടാക്റ്റുകളിൽ {n} ഉണ്ട്. യുപിഐയിൽ {l}-ൽ അവസാനിക്കുന്ന ഈ നമ്പർ {u} എന്ന പേരിലാണ്. {u}-ന് പണം അയക്കണോ? അതെ അല്ലെങ്കിൽ വേണ്ട എന്ന് പറയൂ."),
 "upi_diff": ("Please check. In your phone contacts, number ending {l} is saved as {n}, but on UPI it is registered to {u}. Do you want to send money to {u}? Say yes or no.",
              "ശ്രദ്ധിക്കൂ. നിങ്ങളുടെ ഫോൺ കോൺടാക്റ്റുകളിൽ {l}-ൽ അവസാനിക്കുന്ന നമ്പർ {n} എന്നാണ് സേവ് ചെയ്തിരിക്കുന്നത്, പക്ഷേ യുപിഐയിൽ ഇത് {u} എന്ന പേരിലാണ്. {u}-ന് പണം അയക്കണോ? അതെ അല്ലെങ്കിൽ വേണ്ട എന്ന് പറയൂ."),
 "upi_none": ("Number ending {l} is not on UPI. Nothing was prepared.", "{l}-ൽ അവസാനിക്കുന്ന നമ്പർ യുപിഐയിൽ ഇല്ല. ഒന്നും തയ്യാറാക്കിയില്ല."),
 "upi_noname": ("Number ending {l} has a test UPI account, but no name is registered for it, so I cannot tell you who it belongs to. Nothing was prepared.",
                "{l}-ൽ അവസാനിക്കുന്ന നമ്പറിന് ടെസ്റ്റ് യുപിഐ അക്കൗണ്ട് ഉണ്ട്, പക്ഷേ പേര് രജിസ്റ്റർ ചെയ്തിട്ടില്ല. അതിനാൽ ആരുടേതാണെന്ന് പറയാനാവില്ല. ഒന്നും തയ്യാറാക്കിയില്ല."),
 "upi_unnamed": ("Number ending {l} is on UPI, but no name is registered for it, so I cannot say who it belongs to. Please check the number carefully. Do you want to send money to the number ending {l}? Say yes or no.",
                 "{l}-ൽ അവസാനിക്കുന്ന നമ്പർ യുപിഐയിൽ ഉണ്ട്, പക്ഷേ പേര് രജിസ്റ്റർ ചെയ്തിട്ടില്ല, അതിനാൽ ആരുടേതാണെന്ന് പറയാനാവില്ല. നമ്പർ ശ്രദ്ധിച്ച് പരിശോധിക്കൂ. {l}-ൽ അവസാനിക്കുന്ന നമ്പറിലേക്ക് പണം അയക്കണോ? അതെ അല്ലെങ്കിൽ വേണ്ട എന്ന് പറയൂ."),
 "upi_self": ("That is your own number. Nothing was prepared.", "അത് നിങ്ങളുടെ സ്വന്തം നമ്പറാണ്. ഒന്നും തയ്യാറാക്കിയില്ല."),
 "upi_full": ("Your contact list in Vaani is full. Remove some contacts to pay a new number. Nothing was prepared.",
              "വാണിയിലെ കോൺടാക്റ്റ് ലിസ്റ്റ് നിറഞ്ഞു. പുതിയ നമ്പറിലേക്ക് അയക്കാൻ ചിലത് മാറ്റൂ. ഒന്നും തയ്യാറാക്കിയില്ല."),
 "upi_down": ("I could not reach UPI just now. Nothing was sent. Please try again in a minute.",
              "ഇപ്പോൾ യുപിഐയുമായി ബന്ധപ്പെടാനായില്ല. പണം അയച്ചില്ല. ഒരു മിനിറ്റ് കഴിഞ്ഞ് വീണ്ടും ശ്രമിക്കൂ."),
 "notupi": ("this number is not on UPI. Nothing was sent.", "ഈ നമ്പർ യുപിഐയിൽ ഇല്ല. പണം അയച്ചില്ല."),
 "declined": ("Your bank declined this payment: {why}. No money was taken from your account.",
              "ബാങ്ക് ഈ പേയ്മെന്റ് നിരസിച്ചു: {why}. നിങ്ങളുടെ അക്കൗണ്ടിൽ നിന്ന് പണം പോയിട്ടില്ല."),
 "processing": ("Your bank has not confirmed this payment yet. It will not be sent twice. Ask me for the payment status in a minute.",
                "ബാങ്ക് ഈ പേയ്മെന്റ് ഇതുവരെ സ്ഥിരീകരിച്ചിട്ടില്ല. ഇത് രണ്ടുതവണ അയക്കില്ല. ഒരു മിനിറ്റ് കഴിഞ്ഞ് പേയ്മെന്റ് സ്റ്റാറ്റസ് ചോദിക്കൂ."),
 "failed": ("The payment could not be completed: {r}", "പേയ്മെന്റ് പൂർത്തിയായില്ല: {r}"),
 "cancelled": ("Cancelled. Nothing was sent.", "റദ്ദാക്കി. പണം അയച്ചിട്ടില്ല."),
 "over": ("That is more than the test limit of {lim} rupees per payment. Nothing was prepared.", "ഇത് ഒരു പേയ്മെന്റിനുള്ള പരിധിയായ {lim} രൂപയിൽ കൂടുതലാണ്. ഒന്നും തയ്യാറാക്കിയില്ല."),
 "daylim": ("That would pass today's test limit of {lim} rupees. Nothing was prepared.", "ഇത് ഇന്നത്തെ പരിധിയായ {lim} രൂപ കടക്കും. ഒന്നും തയ്യാറാക്കിയില്ല."),
 "nobal": ("Your balance is not enough for that. Nothing was sent.", "ബാലൻസ് മതിയാകില്ല. പണം അയച്ചില്ല."),
 "badamt": ("The amount must be more than zero.", "തുക പൂജ്യത്തിൽ കൂടുതലായിരിക്കണം."),
 "noacct": ("I could not find your primary account.", "നിങ്ങളുടെ പ്രധാന അക്കൗണ്ട് കണ്ടെത്താനായില്ല."),
 "missing": ("I could not find that payment request.", "ആ പേയ്മെന്റ് അഭ്യർത്ഥന കണ്ടെത്താനായില്ല."),
 "scam_police": ("Stop. This sounds like a fraud. Police, CBI and customs never ask for money on a call, and there is no such thing as a digital arrest. I have stopped, and no money was sent. Please talk to a family member. If you already paid someone, call 1930, the cyber crime helpline.",
                 "ശ്രദ്ധിക്കൂ, ഇത് തട്ടിപ്പാകാം. പോലീസോ സിബിഐയോ കസ്റ്റംസോ ഫോണിൽ പണം ചോദിക്കില്ല. ഡിജിറ്റൽ അറസ്റ്റ് എന്നൊന്നില്ല. ഞാൻ നിർത്തി, പണമൊന്നും അയച്ചിട്ടില്ല. വീട്ടിലുള്ളവരോട് സംസാരിക്കൂ. പണം ഇതിനകം നൽകിയെങ്കിൽ സൈബർ ക്രൈം ഹെൽപ്ലൈൻ 1930-ൽ വിളിക്കൂ."),
 "scam_prize": ("Stop. This sounds like a fraud. You never need your PIN, or to pay anything, to receive money. A prize, refund or job that asks for money first is a fraud. I have stopped, and no money was sent. Please talk to a family member. If you already paid someone, call 1930, the cyber crime helpline.",
                "ശ്രദ്ധിക്കൂ, ഇത് തട്ടിപ്പാകാം. പണം കിട്ടാൻ പിൻ നൽകുകയോ പണം അടയ്ക്കുകയോ വേണ്ട. സമ്മാനത്തിനോ റീഫണ്ടിനോ ജോലിക്കോ ആദ്യം പണം ചോദിച്ചാൽ അത് തട്ടിപ്പാണ്. ഞാൻ നിർത്തി, പണമൊന്നും അയച്ചിട്ടില്ല. വീട്ടിലുള്ളവരോട് സംസാരിക്കൂ. പണം ഇതിനകം നൽകിയെങ്കിൽ സൈബർ ക്രൈം ഹെൽപ്ലൈൻ 1930-ൽ വിളിക്കൂ."),
 "scam_bank": ("Stop. This sounds like a fraud. Your bank never asks for KYC, an OTP or your PIN on a call, and never asks you to install an app. I have stopped, and no money was sent. Please talk to a family member. If you already paid someone, call 1930, the cyber crime helpline.",
               "ശ്രദ്ധിക്കൂ, ഇത് തട്ടിപ്പാകാം. ബാങ്ക് ഫോണിൽ കെവൈസിയോ ഒടിപിയോ പിന്നോ ചോദിക്കില്ല, ഒരു ആപ്പും ഇൻസ്റ്റാൾ ചെയ്യാൻ പറയില്ല. ഞാൻ നിർത്തി, പണമൊന്നും അയച്ചിട്ടില്ല. വീട്ടിലുള്ളവരോട് സംസാരിക്കൂ. പണം ഇതിനകം നൽകിയെങ്കിൽ സൈബർ ക്രൈം ഹെൽപ്ലൈൻ 1930-ൽ വിളിക്കൂ."),
 "scam_story": ("Stop. This sounds like a fraud. Fraudsters invent an emergency, a relative in trouble, or a reason to hurry or keep it secret. I have stopped, and no money was sent. Please talk to a family member. If you already paid someone, call 1930, the cyber crime helpline.",
                "ശ്രദ്ധിക്കൂ, ഇത് തട്ടിപ്പാകാം. ബന്ധുവിന് ആപത്ത്, അത്യാവശ്യം, രഹസ്യമായി വെക്കണം എന്നൊക്കെ പറഞ്ഞാണ് തട്ടിപ്പുകാർ പണം വാങ്ങുന്നത്. ഞാൻ നിർത്തി, പണമൊന്നും അയച്ചിട്ടില്ല. വീട്ടിലുള്ളവരോട് സംസാരിക്കൂ. പണം ഇതിനകം നൽകിയെങ്കിൽ സൈബർ ക്രൈം ഹെൽപ്ലൈൻ 1930-ൽ വിളിക്കൂ."),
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
M["success_ref"] = tuple(m.replace(". ", f". {r} ", 1) for m, r in zip(M["success"], ("UPI reference number ends in {r}.", "യുപിഐ റഫറൻസ് നമ്പർ {r}-ൽ അവസാനിക്കുന്നു.")))
WHY = {"U30": ("the receiving bank did not accept it", "സ്വീകരിക്കുന്ന ബാങ്ക് സ്വീകരിച്ചില്ല", "पैसे पाने वाले बैंक ने इसे स्वीकार नहीं किया")}   # NPCI-style codes, said plainly
M["lang_hi"] = ("Okay, I will reply in Hindi.", "ശരി, ഇനി ഹിന്ദിയിൽ മറുപടി നൽകാം.")
# Hindi in everyday words, the way people say them (बैलेंस, अकाउंट, पेमेंट, पिन). Vaani speaks as a woman: "सकती हूं", "दूंगी".
HI = {
 "welcome_new": "वाणी में आपका स्वागत है, {n}। आप बैलेंस देख सकते हैं या पैसे भेज सकते हैं। बताइए, क्या करना है?",
 "welcome_back": "फिर से स्वागत है, {n}। आज क्या करना है?",
 "bal": "आपके {acct} अकाउंट में {a} रुपये का बैलेंस है।",
 "noheard": "मैं ठीक से सुन नहीं पाई। कृपया एक बार फिर बोलिए।",
 "numbers": "चलिए नंबर से करते हैं। बैलेंस के लिए एक बोलिए, पैसे भेजने के लिए दो, और पिछले पेमेंट के लिए तीन।",
 "unknown": "मैं आपका बैलेंस बता सकती हूं, पैसे भेज सकती हूं, कॉन्टैक्ट ढूंढ सकती हूं, पिछले पेमेंट सुना सकती हूं, पेमेंट का स्टेटस बता सकती हूं, भाषा बदल सकती हूं, या आपके इमरजेंसी कॉन्टैक्ट को कॉल कर सकती हूं।",
 "askpayee": "किसे भेजना है?",
 "askamt": "{n} को कितने रुपये भेजने हैं?",
 "notfound": "यह कॉन्टैक्ट डेमो डायरेक्टरी में नहीं है। कुछ भी तैयार नहीं किया गया।",
 "found_mine": "आपके फ़ोन कॉन्टैक्ट में {n} मिले। मोबाइल नंबर {l} पर खत्म होता है। क्या आप इन्हें पैसे भेजना चाहते हैं? हां या नहीं बोलिए।",
 "notfound_mine": "यह नाम आपके फ़ोन कॉन्टैक्ट या डेमो डायरेक्टरी में नहीं मिला। कुछ भी तैयार नहीं किया गया।",
 "addc": "फ़ोन से लोगों को जोड़ने के लिए स्क्रीन पर Add from phone contacts बटन दबाइए। किसे जोड़ना है, यह आप चुनते हैं।",
 "found": "{c} में {n} मिले। रजिस्टर्ड मोबाइल नंबर {l} पर खत्म होता है। क्या आप इन्हें पैसे भेजना चाहते हैं? हां या नहीं बोलिए।",
 "pick": "मुझे ये मिले: {o}। एक, दो या तीन बोलिए।",
 "narrow": "इस नाम के {k} कॉन्टैक्ट हैं। कृपया पूरा नाम, शहर, या मोबाइल नंबर के आखिरी चार अंक बोलिए।",
 "contacts": "मुझे ये मिले: {o}।",
 "confirm_pay": "आप अपने {acct} अकाउंट से {n} को {a} रुपये भेज रहे हैं। इस डेमो पेमेंट को मंज़ूरी देने के लिए कीपैड पर अपना चार अंकों का पिन डालिए।",
 "confirm_bio": "आप अपने {acct} अकाउंट से {n} को {a} रुपये भेज रहे हैं। फिंगरप्रिंट या चेहरे से मंज़ूरी दीजिए, या अपना पिन टाइप कीजिए।",
 "pinvoice": "कृपया अपना पिन कीपैड पर टाइप कीजिए। पिन कभी भी बोलकर मत बताइए।",
 "badpin": "पिन सही नहीं था। पैसे नहीं भेजे गए। आपके पास {k} कोशिशें बची हैं।",
 "locked": "कई बार गलत पिन डाला गया। पेमेंट 5 मिनट के लिए बंद कर दिए गए हैं। पैसे नहीं भेजे गए।",
 "expired": "इस पेमेंट का समय खत्म हो गया। पैसे नहीं भेजे गए। कृपया फिर से शुरू कीजिए।",
 "success": "{n} को {a} रुपये भेज दिए गए। आपका बचा हुआ बैलेंस {b} रुपये है।",
 "success_ref": "{n} को {a} रुपये भेज दिए गए। यूपीआई रेफरेंस नंबर {r} पर खत्म होता है। आपका बचा हुआ बैलेंस {b} रुपये है।",
 "upi_num": "{l} पर खत्म होने वाला नंबर यूपीआई पर {u}{c} के नाम से है। क्या आप {u} को पैसे भेजना चाहते हैं? हां या नहीं बोलिए।",
 "upi_mine": "आपके फ़ोन कॉन्टैक्ट में {n} मिले। यूपीआई पर {l} पर खत्म होने वाला यह नंबर {u} के नाम से रजिस्टर्ड है। क्या आप {u} को पैसे भेजना चाहते हैं? हां या नहीं बोलिए।",
 "upi_diff": "ध्यान दीजिए। आपके फ़ोन में {l} पर खत्म होने वाला नंबर {n} नाम से सेव है, लेकिन यूपीआई पर यह {u} के नाम से रजिस्टर्ड है। क्या आप {u} को पैसे भेजना चाहते हैं? हां या नहीं बोलिए।",
 "upi_none": "{l} पर खत्म होने वाला नंबर यूपीआई पर नहीं है। कुछ भी तैयार नहीं किया गया।",
 "upi_unnamed": "{l} पर खत्म होने वाला नंबर यूपीआई पर है, लेकिन उस पर कोई नाम रजिस्टर्ड नहीं है, इसलिए मैं नहीं बता सकती कि यह किसका है। कृपया नंबर ध्यान से जांच लीजिए। क्या आप {l} पर खत्म होने वाले नंबर पर पैसे भेजना चाहते हैं? हां या नहीं बोलिए।",
 "upi_noname": "{l} पर खत्म होने वाले नंबर का टेस्ट यूपीआई अकाउंट है, लेकिन उस पर कोई नाम रजिस्टर्ड नहीं है, इसलिए मैं नहीं बता सकती कि यह किसका है। कुछ भी तैयार नहीं किया गया।",
 "upi_self": "यह आपका अपना नंबर है। कुछ भी तैयार नहीं किया गया।",
 "upi_full": "वाणी में आपकी कॉन्टैक्ट लिस्ट भर गई है। नए नंबर पर भेजने के लिए कुछ कॉन्टैक्ट हटाइए। कुछ भी तैयार नहीं किया गया।",
 "upi_down": "अभी यूपीआई से संपर्क नहीं हो पाया। पैसे नहीं भेजे गए। एक मिनट बाद फिर कोशिश कीजिए।",
 "notupi": "यह नंबर यूपीआई पर नहीं है। पैसे नहीं भेजे गए।",
 "declined": "आपके बैंक ने यह पेमेंट मना कर दिया: {why}। आपके अकाउंट से कोई पैसा नहीं कटा।",
 "processing": "आपके बैंक ने अभी तक इस पेमेंट की पुष्टि नहीं की है। यह दो बार नहीं भेजा जाएगा। एक मिनट बाद मुझसे पेमेंट का स्टेटस पूछिए।",
 "failed": "पेमेंट पूरा नहीं हो सका: {r}",
 "cancelled": "रद्द कर दिया। पैसे नहीं भेजे गए।",
 "over": "यह एक पेमेंट की टेस्ट लिमिट {lim} रुपये से ज़्यादा है। कुछ भी तैयार नहीं किया गया।",
 "daylim": "इससे आज की टेस्ट लिमिट {lim} रुपये पार हो जाएगी। कुछ भी तैयार नहीं किया गया।",
 "nobal": "इसके लिए आपका बैलेंस काफ़ी नहीं है। पैसे नहीं भेजे गए।",
 "badamt": "रकम शून्य से ज़्यादा होनी चाहिए।",
 "noacct": "आपका मुख्य अकाउंट नहीं मिला।",
 "missing": "वह पेमेंट रिक्वेस्ट नहीं मिली।",
 "scam_police": "रुकिए, यह धोखाधड़ी हो सकती है। पुलिस, सीबीआई या कस्टम कभी फ़ोन पर पैसे नहीं माँगते, और डिजिटल अरेस्ट जैसा कुछ नहीं होता। मैंने रोक दिया है, कोई पैसा नहीं भेजा गया। घर के किसी सदस्य से बात कीजिए। अगर पैसे दे चुके हैं, तो साइबर क्राइम हेल्पलाइन 1930 पर कॉल कीजिए।",
 "scam_prize": "रुकिए, यह धोखाधड़ी हो सकती है। पैसे पाने के लिए कभी पिन डालना या पैसे भरना नहीं पड़ता। इनाम, रिफंड या नौकरी के लिए पहले पैसे माँगे जाएँ, तो वह धोखा है। मैंने रोक दिया है, कोई पैसा नहीं भेजा गया। घर के किसी सदस्य से बात कीजिए। अगर पैसे दे चुके हैं, तो साइबर क्राइम हेल्पलाइन 1930 पर कॉल कीजिए।",
 "scam_bank": "रुकिए, यह धोखाधड़ी हो सकती है। बैंक कभी फ़ोन पर केवाईसी, ओटीपी या पिन नहीं माँगता, और कोई ऐप डालने को नहीं कहता। मैंने रोक दिया है, कोई पैसा नहीं भेजा गया। घर के किसी सदस्य से बात कीजिए। अगर पैसे दे चुके हैं, तो साइबर क्राइम हेल्पलाइन 1930 पर कॉल कीजिए।",
 "scam_story": "रुकिए, यह धोखाधड़ी हो सकती है। धोखेबाज़ किसी रिश्तेदार की मुसीबत, जल्दबाज़ी या बात छुपाने की वजह बताकर पैसे मँगवाते हैं। मैंने रोक दिया है, कोई पैसा नहीं भेजा गया। घर के किसी सदस्य से बात कीजिए। अगर पैसे दे चुके हैं, तो साइबर क्राइम हेल्पलाइन 1930 पर कॉल कीजिए।",
 "hist": "आपके पिछले पेमेंट: {i}।",
 "nohist": "अभी तक कोई पेमेंट नहीं हुआ है।",
 "status": "आपका पिछला पेमेंट: {n} को {a} रुपये, {s}।",
 "yesno": "कृपया हां या नहीं बोलिए। आप स्क्रीन पर Yes या No भी दबा सकते हैं।",
 "emerg_ask": "क्या मैं आपके इमरजेंसी कॉन्टैक्ट, {n}, को कॉल करूं? हां या नहीं बोलिए।",
 "emerg_none": "आपने कोई इमरजेंसी कॉन्टैक्ट नहीं जोड़ा है।",
 "emerg_call": "अभी {n} को कॉल कर रही हूं। यह डेमो है, इसलिए असली कॉल नहीं जाएगी।",
 "lang_en": "ठीक है, अब मैं इंग्लिश में जवाब दूंगी।",
 "lang_ml": "ठीक है, अब मैं मलयालम में जवाब दूंगी।",
 "lang_hi": "ठीक है, अब मैं हिंदी में जवाब दूंगी।",
 "bye": "ठीक है। जब भी ज़रूरत हो, हे वाणी बोलिए।",
 "lang_keep": "मैं {ln} में ही जवाब देती रहूंगी। बदलने के लिए सेटिंग्स खोलिए, या बोलिए: भाषा बदलो।",
}
assert set(HI) == set(M), set(HI) ^ set(M)
for _k in M: M[_k] = M[_k][:2] + (HI[_k],)
M.update({   # English, Malayalam, Hindi
 "bal_bank": ("Your bank shows the balance of your {acct} account only after you enter your UPI PIN. Please check it in your bank's app for now.",
              "യുപിഐ പിൻ നൽകിയാൽ മാത്രമേ ബാങ്ക് നിങ്ങളുടെ {acct} അക്കൗണ്ടിലെ ബാലൻസ് കാണിക്കൂ. ഇപ്പോൾ ബാങ്കിന്റെ ആപ്പിൽ നോക്കൂ.",
              "आपका बैंक {acct} अकाउंट का बैलेंस यूपीआई पिन डालने के बाद ही बताता है। अभी के लिए बैंक के ऐप में देख लीजिए।"),
 "success_bank": ("Your payment of {a} rupees to {n} was successful. The UPI reference number ends in {r}.",
                  "{n}-ന് {a} രൂപ വിജയകരമായി അയച്ചു. യുപിഐ റഫറൻസ് നമ്പർ {r}-ൽ അവസാനിക്കുന്നു.",
                  "{n} को {a} रुपये भेज दिए गए। यूपीआई रेफरेंस नंबर {r} पर खत्म होता है।"),
 "ask_num": ("I could not find {n} in your contacts. Tell me {n}'s ten digit mobile number, and I will check on UPI whose number it is. Or say cancel.",
             "{n} നിങ്ങളുടെ കോൺടാക്റ്റുകളിൽ ഇല്ല. {n}-ന്റെ പത്തക്ക മൊബൈൽ നമ്പർ പറയൂ, അത് ആരുടേതാണെന്ന് യുപിഐയിൽ നോക്കാം. അല്ലെങ്കിൽ റദ്ദാക്കൂ എന്ന് പറയൂ.",
             "{n} आपके कॉन्टैक्ट में नहीं मिले। {n} का दस अंकों का मोबाइल नंबर बोलिए, मैं यूपीआई पर देखूंगी कि यह नंबर किसका है। या कैंसल बोलिए।"),
 "ask_num_who": ("I could not find that name in your contacts. Tell me their ten digit mobile number, and I will check on UPI whose number it is. Or say cancel.",
                 "ആ പേര് നിങ്ങളുടെ കോൺടാക്റ്റുകളിൽ ഇല്ല. അവരുടെ പത്തക്ക മൊബൈൽ നമ്പർ പറയൂ, അത് ആരുടേതാണെന്ന് യുപിഐയിൽ നോക്കാം. അല്ലെങ്കിൽ റദ്ദാക്കൂ എന്ന് പറയൂ.",
                 "यह नाम आपके कॉन्टैक्ट में नहीं मिला। उनका दस अंकों का मोबाइल नंबर बोलिए, मैं यूपीआई पर देखूंगी कि यह नंबर किसका है। या कैंसल बोलिए।"),
 "ask_num_again": ("I heard {k} digits. Please say all ten digits of the mobile number, or say cancel.",
                   "{k} അക്കങ്ങൾ കേട്ടു. മൊബൈൽ നമ്പറിന്റെ പത്ത് അക്കങ്ങളും പറയൂ, അല്ലെങ്കിൽ റദ്ദാക്കൂ എന്ന് പറയൂ.",
                   "मैंने {k} अंक सुने। मोबाइल नंबर के पूरे दस अंक बोलिए, या कैंसल बोलिए।"),
 "upi_asked": ("Please check. You asked for {n}, but number ending {l} is registered on UPI to {u}. Do you want to send money to {u}? Say yes or no.",
               "ശ്രദ്ധിക്കൂ. നിങ്ങൾ പറഞ്ഞത് {n} എന്നാണ്, പക്ഷേ {l}-ൽ അവസാനിക്കുന്ന നമ്പർ യുപിഐയിൽ {u}-ന്റെ പേരിലാണ്. {u}-ന് പണം അയക്കണോ? അതെ അല്ലെങ്കിൽ വേണ്ട എന്ന് പറയൂ.",
               "ध्यान दीजिए। आपने {n} कहा था, लेकिन {l} पर खत्म होने वाला नंबर यूपीआई पर {u} के नाम से रजिस्टर्ड है। क्या आप {u} को पैसे भेजना चाहते हैं? हां या नहीं बोलिए।"),
})
WHY.update({"Z9": ("there is not enough money in your account", "അക്കൗണ്ടിൽ ആവശ്യത്തിന് പണമില്ല", "आपके अकाउंट में पैसे काफ़ी नहीं हैं"),
            "ZM": ("the UPI PIN was not correct", "യുപിഐ പിൻ തെറ്റായിരുന്നു", "यूपीआई पिन सही नहीं था"),
            "Z6": ("the UPI PIN was wrong too many times. Please try again tomorrow", "യുപിഐ പിൻ പല തവണ തെറ്റി. നാളെ വീണ്ടും ശ്രമിക്കൂ", "यूपीआई पिन कई बार गलत हुआ। कल फिर कोशिश कीजिए")})
LANGS = ("en", "ml", "hi")
LI = {"en": 0, "ml": 1, "hi": 2}            # which wording a language uses
LANG_NAME = {"en": ("English", "ഇംഗ്ലീഷ്", "इंग्लिश"), "ml": ("Malayalam", "മലയാളം", "मलयालम"), "hi": ("Hindi", "ഹിന്ദി", "हिंदी")}
# Every Malayalam or Hindi reply also gets its English twin (EN_OF), so a browser with no Malayalam voice can say the same reply
# naturally in English while the screen shows Malayalam. Cleared at the start of each request.
EN_OF = {}
def t(key, lang, **kw):
    if lang not in ("ml", "hi"): return M[key][0].format(**kw)
    msg = M[key][LI[lang]].format(**kw)
    EN_OF[msg] = M[key][0].format(**{k: EN_OF.get(v, v) if isinstance(v, str) else v for k, v in kw.items()})
    return msg
def t2(key, lang, parts):   # a reply built from parts that are themselves worded per language: parts(lang) -> fields
    msg = t(key, lang, **parts(lang))
    if lang in ("ml", "hi"): EN_OF[msg] = t(key, "en", **parts("en"))
    return msg

# ---------- understanding English, Malayalam, Manglish, Hindi and Hinglish ----------
DV = "\u0900-\u0963\u0966-\u097f"          # Devanagari letters and signs, without the full stop "।"
DV_RE = re.compile(f"[{DV}]")
DV_NUKTA = str.maketrans({"\u0958": "\u0915", "\u0959": "\u0916", "\u095a": "\u0917", "\u095b": "\u091c", "\u095c": "\u0921",
                          "\u095d": "\u0922", "\u095e": "\u092b", "\u095f": "\u092f", "\u093c": None, "\u0901": "\u0902",
                          **{chr(0x0966 + i): str(i) for i in range(10)}})
def dvfix(x): return x.translate(DV_NUKTA)   # one spelling for Hindi: no nukta dot (ज़ = ज), ँ written as ं, ५०० as 500
def dv(words): return [dvfix(w) for w in words.split("|")]
def toks(x): return re.findall(f"[\\w\u0d00-\u0d7f{DV}]+", x.lower())
def has(x, words): return any(w in x for w in words)
def sends(x): return has(x, SEND) or re.search(r"\bpay\b", x) is not None    # "pay" as a word, not "payment"
# Malayalam-script entries include English words as Chrome writes them when it listens in Malayalam ("സെൻഡ്" = send).
# Scams, in the words people repeat after a fraudster's call: (English, Hinglish and Manglish as a regex of whole words,
# Malayalam and Hindi as parts of words). Three kinds, each with its own warning that says why it is a fraud:
# police (fake police, CBI, customs, courier, "digital arrest"), prize (lottery, refund, cashback, a PIN "to receive money",
# doubling money, task jobs) and bank (KYC, OTP, blocked account or SIM, Aadhaar or PAN, power cut, screen-sharing apps).
# Gifts, electricity bills and the word "jeet" (also a name) are left alone: people pay those every day.
SCAM_KINDS = {
 "police": (r"police\w*|polis|arrest\w*|c\.?b\.?i|customs|courier|parcel|narcotics?|warrant|giraftar\w*|girftar\w*|money laundering",
            ["പോലീസ്", "പൊലീസ്", "അറസ്റ്റ്", "സിബിഐ", "കസ്റ്റംസ്", "കൊറിയർ", "പാഴ്സൽ", "പാർസൽ", "മയക്കുമരുന്ന്"]
            + dv("पुलिस|गिरफ्तार|अरेस्ट|सीबीआई|कस्टम्स|कस्टम विभाग|कस्टम अधिकारी|कूरियर|कुरियर|पार्सल|वारंट|मनी लॉन्ड्रिंग")),
 "prize": (r"lottery|lotteries|lotto|prize|lucky draw|bumper|jackpot|kbc|crorepati|inaam|inam|winner|won(?!['’])|refund|cash ?back"
           r"|reward points?|double (?:your |the |my )?money|(?:money|paise?|paisa|amount) double|invest(?:ment|ments|ing|ed)?|crypto|bitcoin|trading"
           r"|part[ -]?time job|work from home|online task"
           r"|(?:receive|recieve|get)\b[^.]{0,40}\b(?:pin|qr|scan)|(?:pin|qr|scan)\b[^.]{0,40}\b(?:receive|recieve)"
           r"|paise? (?:lene|paane|pane) ke liye|pin (?:dalo|daalo|daliye|batao|bataiye)",
           ["ലോട്ടറി", "ബമ്പർ", "ലക്കി ഡ്രോ", "സമ്മാനത്തുക", "റീഫണ്ട്", "ക്യാഷ്ബാക്ക്", "ഇരട്ടിയാക്ക", "ഇൻവെസ്റ്റ്", "നിക്ഷേപ",
            "ക്രിപ്റ്റോ", "ട്രേഡിംഗ്", "പാർട്ട് ടൈം", "പണം കിട്ടാൻ", "പൈസ കിട്ടാൻ"]
           + dv("लॉटरी|लाटरी|इनाम|ईनाम|पुरस्कार|लकी ड्रॉ|केबीसी|करोड़पति|जैकपॉट|रिफंड|कैशबैक|पैसे डबल|पैसा डबल|डबल कर|इन्वेस्ट|निवेश|क्रिप्टो"
                "|ट्रेडिंग|पार्ट टाइम|वर्क फ्रॉम होम|पैसे पाने के लिए|पैसे लेने के लिए|पिन डालो|पिन डालिए|पिन बताओ|पिन बताइए")),
 "bank": (r"kyc|k\.? ?y\.? ?c|otp|o\.? ?t\.? ?p|blocked|block (?:ho|kar)\w*|band ho (?:jayega|jaega|gaya)|account (?:band|suspend\w*|frozen|freez\w*)"
          r"|suspended|sim (?:card )?(?:block\w*|band|deactivat\w*)|aadhaa?r|pan card|customer care|helpline|any ?desk|team ?viewer"
          r"|quick ?support|screen ?shar\w*|remote (?:app|access)|apk|electricity (?:bill )?(?:cut|disconnect\w*)"
          r"|(?:bijli|light|power|current) (?:kat|cut|katne|pokum|povum)\w*|disconnect\w*|fuse oor\w*"
          r"|bank (?:se |ka |wale |waale )?(?:call|phone|fon)\w*|call(?:ed)? from (?:the |my )?bank"
          r"|bank (?:manager|officer|employee|staff) (?:called|said|asked|bola|ne bola)",
          ["ഒടിപി", "ഓടിപി", "കെവൈസി", "ബ്ലോക്ക്", "ആധാർ", "പാൻ കാർഡ്", "കസ്റ്റമർ കെയർ", "ഹെൽപ്ലൈൻ", "ഹെൽപ് ലൈൻ", "എനിഡെസ്ക്",
           "ആനിഡെസ്ക്", "എനി ഡെസ്ക്", "സ്ക്രീൻ ഷെയർ", "കറന്റ് കട്ട്", "ഫ്യൂസ് ഊര", "ബാങ്കിൽ നിന്ന് വിളി", "ബാങ്കിൽ നിന്ന് കോൾ"]
          + dv("ओटीपी|केवाईसी|ब्लॉक|खाता बंद|अकाउंट बंद|सिम बंद|आधार|पैन कार्ड|कस्टमर केयर|हेल्पलाइन|एनीडेस्क|एनी डेस्क|टीमव्यूअर|स्क्रीन शेयर"
               "|बिजली कट|बिजली काट|कनेक्शन कट|बैंक से कॉल|बैंक से फोन|बैंक का कॉल|बैंक का फोन|बैंक वालों का|बैंक मैनेजर")),
}
SCAM_KINDS = {k: (re.compile(rf"\b(?:{lat})\b"), nat) for k, (lat, nat) in SCAM_KINDS.items()}
def scam_kind(low):   # "police", "prize", "bank" or None; police first, so "digital arrest" is not read as a bank scam
    return next((k for k, (lat, nat) in SCAM_KINDS.items() if lat.search(low) or has(low, nat)), None)
CANCEL = ["cancel", "stop", "go back", "നിർത്ത", "റദ്ദ്", "റദ്ദാക്ക", "തിരികെ", "ക്യാൻസൽ", "കാൻസൽ", "സ്റ്റോപ്പ്"]
REPEAT = ["repeat", "again", "onnoode", "വീണ്ടും", "ഒന്നുകൂടി"]
BAL = ["balance", "paisa", "ബാലൻസ്", "ബാലന്‍സ്", "പൈസ"]
HIST = ["transaction", "history", "statement", "ഇടപാട്", "ട്രാൻസാക്ഷൻ", "ഹിസ്റ്ററി", "സ്റ്റേറ്റ്മെന്റ്"]
STATUS = ["status", "സ്റ്റാറ്റസ്"]
SEND = ["send", "transfer", "ayakk", "ayach", "kodukk", "അയക്ക", "അയയ്ക്ക", "ട്രാൻസ്ഫർ", "കൊടുക്ക", "സെൻഡ്", "സെന്റ്"]
EMERG = ["emergency", "അടിയന്തര", "എമർജൻസി"]       # always the emergency flow
HELP = ["help", "sahayam", "സഹായം", "ഹെൽപ്പ്"]     # emergency only when no payment is asked for ("help me send money")
ADDC = ["add contact", "add a contact", "add contacts", "phone contact", "import contact", "കോൺടാക്റ്റ് ചേർക്ക", "കോൺടാക്ട് ചേർക്ക"]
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
# Hindi and Hinglish: Devanagari as Chrome writes it when it listens in Hindi (English words too: "बैलेंस" = balance,
# "सेंड" = send), and Hindi heard or typed in Latin letters ("mera balance kitna hai", "Priya ko 500 bhejo").
CANCEL += dv("कैंसल|कैंसिल|रद्द|रुको|रुकिए|रहने दो|बंद करो|स्टॉप|ruko|rukiye|radd|rehne do|rahne do|band karo")
REPEAT += dv("फिर से बोल|फिर से बता|दोबारा बोल|दोबारा बता|दुबारा बोल|क्या कहा|phir se bol|phir se bata|fir se bol|dobara bol|dobara bata|kya kaha")
BAL += dv("बैलेंस|बेलेंस|बैलेन्स|कितने पैसे|कितना पैसा|खाते में कितना|शेष राशि|kitne paise|kitna paisa|khate mein kitna")
HIST += dv("लेन-देन|लेनदेन|लेन देन|ट्रांजैक्शन|ट्रांजेक्शन|ट्रांसेक्शन|हिस्ट्री|स्टेटमेंट|पिछले पेमेंट|पिछली पेमेंट|पिछले भुगतान|lenden|len den|len-den|pichhle payment|pichle payment")
STATUS += dv("स्टेटस")
SEND += dv("भेज|ट्रांसफर|सेंड|दे दो|दे दीजिए|पे कर|पेमेंट कर|bhej|de do|dedo|de dijiye|pay kar|payment kar")
EMERG += dv("इमरजेंसी|आपातकाल|imarjensi")
HELP += dv("मदद|सहायता|हेल्प|madad|sahayata|sahayta")
ADDC += dv("कॉन्टैक्ट जोड|कॉन्टैक्ट ऐड|contact jod|contact add")
FIND += dv("ढूंढ|ढूढ|खोज|सर्च|कॉन्टैक्ट|dhundh|dhoondh|dhoond|khoj")
LANGW += dv("भाषा|लैंग्वेज|में बात|में बोल|में जवाब|mein baat|mein bol|mein jawab|me baat|me bol")
BYE += dv("धन्यवाद|शुक्रिया|थैंक यू|थैंक्यू|बाय|बस इतना|और कुछ नहीं|dhanyavaad|dhanyawad|shukriya|bas itna|aur kuch nahi")
YES |= set(dv("हां|हा|हांजी|जी|ठीक|सही|बिल्कुल|बिलकुल|ओके|यस|करो|चलो|haan|haa|ha|haanji|hanji|theek|thik|sahi|bilkul|karo|chalo"))
NO |= set(dv("नहीं|नही|ना|मत|गलत|नो|nahin|nai|na|mat|galat"))
SOFT_YES = set(dv("ji|जी|karo|करो|chalo|चलो|theek|thik|ठीक|sahi|सही"))   # yes only when no "no" word is said with it: "nahi ji", "theek nahi"
def yes_no(w):
    no = bool(w & NO)
    return bool((w - SOFT_YES) & YES) or (bool(w & SOFT_YES) and not no), no
for _i, _w in enumerate(("ek|एक|pehla|pahla|पहला", "do|दो|doosra|dusra|दूसरा", "teen|तीन|teesra|tisra|तीसरा")): ORD[_i] |= set(dv(_w))
# Hindi number words, 1 to 99, in Devanagari and in Latin letters. Hindi multiplies like English: "पांच सौ" / "paanch sau" = 500,
# "दो हजार तीन सौ" = 2300, and has halves: "डेढ सौ" = 150, "ढाई सौ" = 250, "साढे तीन सौ" = 350, "पौने पांच सौ" = 475.
HI_NUM = {}
for _row in """1 एक ek|2 दो do|3 तीन teen tin|4 चार char chaar|5 पांच पाच paanch panch paach|6 छह छः छे chhah chhe chah che|7 सात saat sat|8 आठ aath ath|9 नौ nau
10 दस das|11 ग्यारह gyarah gyaarah gyara|12 बारह barah baarah bara|13 तेरह terah tera|14 चौदह chaudah chauda|15 पंद्रह पन्द्रह pandrah pandra
16 सोलह solah sola|17 सत्रह satrah satra|18 अठारह attharah atharah athara|19 उन्नीस unnees unnis|20 बीस bees bis|21 इक्कीस ikkees ikkis
22 बाईस baees bais baais|23 तेईस teis teyis|24 चौबीस chaubees chaubis|25 पच्चीस pachchees pachees pachis pacchis|26 छब्बीस chhabbees chabbis
27 सत्ताईस sattaees sattais|28 अट्ठाईस अठ्ठाईस atthaees atthais athais|29 उनतीस untees untis|30 तीस tees tis|31 इकतीस iktees iktis
32 बत्तीस battees battis|33 तैंतीस taintees taintis|34 चौंतीस chauntees chauntis|35 पैंतीस paintees paintis|36 छत्तीस chhattees chhattis chattis
37 सैंतीस saintees saintis|38 अड़तीस adtees adtis artis|39 उनतालीस untaalees untalis|40 चालीस chaalees chalis|41 इकतालीस iktaalees iktalis
42 बयालीस bayaalees bayalis|43 तैंतालीस taintaalees taintalis|44 चवालीस चौवालीस chavaalees chawalis|45 पैंतालीस paintaalees paintalis
46 छियालीस chhiyaalees chhiyalis|47 सैंतालीस saintaalees saintalis|48 अड़तालीस adtaalees artalis adtalis|49 उनचास unchaas unchas
50 पचास pachaas pachas|51 इक्यावन ikyaavan ikyavan|52 बावन baavan bavan|53 तिरेपन tirepan|54 चौवन chauvan chauwan|55 पचपन pachpan
56 छप्पन chhappan chappan|57 सत्तावन sattaavan sattavan|58 अट्ठावन atthaavan athavan|59 उनसठ unsath|60 साठ saath sath|61 इकसठ iksath
62 बासठ baasath basath|63 तिरसठ tirsath|64 चौंसठ chaunsath|65 पैंसठ painsath|66 छियासठ chhiyaasath chhiyasath|67 सड़सठ sadsath sarsath
68 अड़सठ adsath arsath|69 उनहत्तर unhattar|70 सत्तर sattar|71 इकहत्तर ikhattar|72 बहत्तर bahattar|73 तिहत्तर tihattar|74 चौहत्तर chauhattar
75 पचहत्तर pachhattar pachattar|76 छिहत्तर chhihattar|77 सतहत्तर satahattar sathattar|78 अठहत्तर athahattar athattar|79 उन्यासी unyaasi unyasi
80 अस्सी assi|81 इक्यासी ikyaasi ikyasi|82 बयासी bayaasi bayasi|83 तिरासी tiraasi tirasi|84 चौरासी chauraasi chaurasi|85 पचासी pachaasi pachasi
86 छियासी chhiyaasi chhiyasi|87 सत्तासी sattaasi sattasi|88 अट्ठासी atthaasi athasi|89 नवासी navaasi navasi|90 नब्बे nabbe
91 इक्यानबे ikyaanbe ikyanve|92 बानबे baanbe banve|93 तिरानबे tiraanbe tiranve|94 चौरानबे chauraanbe chauranve|95 पचानबे pachaanbe pachanve
96 छियानबे chhiyaanbe chhiyanve|97 सत्तानबे sattaanbe sattanve|98 अट्ठानबे atthaanbe athanve|99 निन्यानबे ninyaanbe ninyanve""".replace("\n", "|").split("|"):
    _v, *_ws = _row.split(); HI_NUM.update({dvfix(_x): int(_v) for _x in _ws})
HI_MULT = {dvfix(k): v for k, v in {"sau": 100, "सौ": 100, "hazaar": 1000, "hazar": 1000, "hajar": 1000, "hajaar": 1000, "हज़ार": 1000,
                                    "lakh": 100000, "laakh": 100000, "लाख": 100000}.items()}
HI_FRAC = {dvfix(k): v for k, v in {"dedh": 1.5, "डेढ़": 1.5, "dhai": 2.5, "dhaai": 2.5, "ढाई": 2.5}.items()}    # only before sau/hazaar/lakh
HI_HALF = {dvfix(k): v for k, v in {"sadhe": .5, "saadhe": .5, "साढ़े": .5, "paune": -.25, "पौने": -.25}.items()}  # added to the next number
RUPEE = set(dv("rupaye|rupaiye|rupay|rupee|rupees|rupya|rupiya|rs|रुपये|रुपए|रुपया|रूपये|रूपए|रुपय|रु"))
# These also mean other things: "bhej do" (do = give), "ek baar" (once), Priya Das, "ke saath" (with), "tera" (your).
HI_AMBIG = set(dv("do|दो|ek|एक|das|sath|saath|tera|bara"))
# Words around a name in a Hindi request, never part of it ("Priya ko 500 rupaye bhej dijiye").
HI_FILL = set(dv("को|के|की|का|लिए|मेरा|मेरी|मेरे|मुझे|है|हैं|कितना|कितने|कितनी|करो|कर|करना|कीजिए|करिए|दीजिए|दो|दे|भेजो|भेज|भेजना|भेजिए|भेजने|"
                 "रुपये|रुपए|रुपया|रूपये|पैसे|पैसा|जी|भाई|भैया|दीदी|से|में|और|अभी|प्लीज|सेंड|ट्रांसफर|बैलेंस|पेमेंट|अकाउंट|खाते|खाता|बताओ|बताइए|"
                 "बोलो|वाले|वाली|साहब|नंबर|मोबाइल|पर|वो|यह|ये|आप|आपका|हां|नहीं|ठीक|उसे|इसे|किसको|किसे|ko|ke|ki|ka|liye|mera|meri|mere|mujhe|"
                 "hai|hain|kitna|kitne|kitni|karo|kar|karna|kijiye|kariye|dijiye|de|dedo|bhejo|bhej|bhejna|bhejiye|bhejne|rupaye|rupaiye|rupay|"
                 "rupya|rupiya|paise|bhai|bhaiya|didi|se|mein|aur|abhi|jaldi|batao|bataiye|bolo|wale|waale|wali|sahab|saab|par|wo|woh|yeh|aap|"
                 "aapka|haan|nahi|theek|usko|isko|kisko|kise|ji"))
HI_SKIP = HI_FILL | ((set(HI_NUM) | set(HI_MULT) | set(HI_FRAC) | set(HI_HALF) | RUPEE) - HI_AMBIG)   # never a name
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
# The directory's names and towns as Chrome writes them when it listens in Hindi. Whole words only ("मेरी" is "my", not Mary).
HI_ALIAS = {dvfix(k): v for k, v in {
    "प्रिया": "priya", "अशोक": "ashok", "अनीता": "anitha", "अनिता": "anitha", "रवि": "ravi", "रवी": "ravi", "रविंद्रन": "ravindran",
    "रवींद्रन": "ravindran", "रवीन्द्रन": "ravindran", "फातिमा": "fathima", "श्रीजीत": "sreejith", "श्रीजित": "sreejith", "मीरा": "meera",
    "जोसेफ": "joseph", "सुरेश": "suresh", "लेखा": "lekha", "निखिल": "nikhil", "दिव्या": "divya", "अरुण": "arun", "स्नेहा": "sneha",
    "मोहम्मद": "mohammed", "मुहम्मद": "mohammed", "अब्दुल": "abdul", "रम्या": "remya", "रेम्या": "remya", "विष्णु": "vishnu",
    "गोपिका": "gopika", "थॉमस": "thomas", "थोमस": "thomas", "मैरी": "mary", "बीजू": "biju", "बिजु": "biju", "बिजू": "biju",
    "सौम्या": "soumya", "हरि": "hari", "हरी": "hari", "दीपा": "deepa", "अनिल": "anil", "काव्या": "kavya", "राहुल": "rahul",
    "शाइनी": "shiny", "लक्ष्मी": "lakshmi", "नायर": "nair", "मेनन": "menon", "कुमार": "kumar", "पिल्लई": "pillai", "पिल्लै": "pillai",
    "मैथ्यू": "mathew", "कुरियन": "kurian", "दास": "das", "वर्मा": "varma", "अय्यर": "iyer", "रहमान": "rahman", "अली": "ali",
    "जॉर्ज": "george", "जार्ज": "george", "कृष्णन": "krishnan", "वारियर": "warrier", "वारियार": "warrier", "पणिक्कर": "panicker",
    "पनिक्कर": "panicker", "शर्मा": "sharma", "चाको": "chacko", "कोच्चि": "kochi", "कोची": "kochi", "त्रिशूर": "thrissur",
    "कोझिकोड": "kozhikode", "कोझीकोड": "kozhikode", "तिरुवनंतपुरम": "thiruvananthapuram", "कन्नूर": "kannur", "कोल्लम": "kollam",
    "पलक्कड़": "palakkad", "अलाप्पुझा": "alappuzha", "अलप्पुझा": "alappuzha", "कोट्टायम": "kottayam", "मलप्पुरम": "malappuram",
    "मालाबार": "malabar", "केरल": "kerala", "केरला": "kerala", "रॉयल": "royal", "स्टोर्स": "stores", "स्टोर": "stores", "मेडिकल्स": "medicals",
    "मेडिकल": "medicals", "बेकरी": "bakery", "रेस्टोरेंट": "restaurant", "रेस्टोरेन्ट": "restaurant", "कैफे": "cafe", "होटल": "hotel",
    "सैलून": "salon", "टेलरिंग": "tailoring", "प्रिंटर्स": "printers", "हार्डवेयर": "hardware", "टेक्सटाइल्स": "textiles"}.items()}
STOP = {"send", "transfer", "pay", "rupees", "rupee", "roopa", "rupa", "please", "the", "for", "kku", "inu", "and", "find", "search", "contact", "with", "from", "money", "mobile", "number"}
STOP |= {w for w in HI_SKIP if w.isascii()}
def mlfix(x):   # one spelling for Malayalam and Hindi letters that can be typed two ways, and no invisible joiners
    for k, v in CHILLU.items(): x = x.replace(k, v)
    return dvfix(x).replace("‍", "").replace("‌", "")
def norm(x):
    x = mlfix(x.lower())
    for k in ALIAS_ORDER: x = x.replace(k, " " + ALIAS[k] + " ")
    def hi_word(m):   # a Hindi word: a known name, a word around the name (dropped), or any other name spelled out in Latin letters
        w = m.group(); return " " + (HI_ALIAS.get(w) or ("" if w in HI_SKIP or has(w, SEND) else roman(w))) + " "
    return re.sub(f"[{DV}]+", hi_word, x)
def qtok(x): return [w for w in re.findall(r"[a-z]+", norm(x)) if len(w) > 2 and w not in STOP and not w.startswith(("ayakk", "ayach", "cheyy", "rupe", "transf", "kodukk", "rupay", "rupai", "bhej", "hazaa", "hajaa"))]

# Phone contacts can be saved in English or Malayalam script, and spoken in either. Both are turned into the same rough
# sound-key ("അമ്മ" and "Amma" -> "ama", "ജോസഫ്" and "Joseph" -> skeleton "jsf") so a name matches however it was written.
ML_C = {"ക": "k", "ഖ": "kh", "ഗ": "g", "ഘ": "gh", "ങ": "ng", "ച": "ch", "ഛ": "chh", "ജ": "j", "ഝ": "jh", "ഞ": "nj", "ട": "t", "ഠ": "th",
        "ഡ": "d", "ഢ": "dh", "ണ": "n", "ത": "th", "ഥ": "th", "ദ": "d", "ധ": "dh", "ന": "n", "പ": "p", "ഫ": "ph", "ബ": "b", "ഭ": "bh",
        "മ": "m", "യ": "y", "ര": "r", "ല": "l", "വ": "v", "ശ": "sh", "ഷ": "sh", "സ": "s", "ഹ": "h", "ള": "l", "ഴ": "zh", "റ": "r"}
ML_V = {"അ": "a", "ആ": "aa", "ഇ": "i", "ഈ": "ee", "ഉ": "u", "ഊ": "oo", "ഋ": "ru", "എ": "e", "ഏ": "e", "ഐ": "ai", "ഒ": "o", "ഓ": "o", "ഔ": "au",
        "ം": "m", "ഃ": "h", "ൺ": "n", "ൻ": "n", "ർ": "r", "ൽ": "l", "ൾ": "l", "ൿ": "k"}
ML_S = {"ാ": "aa", "ി": "i", "ീ": "ee", "ു": "u", "ൂ": "oo", "ൃ": "ru", "െ": "e", "േ": "e", "ൈ": "ai", "ൊ": "o", "ോ": "o", "ൌ": "au", "ൗ": "au"}
DV_C = dict(zip("कखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसह", "k kh g gh ng ch chh j jh nj t th d dh n t th d dh n p ph b bh m y r l v sh sh s h".split()))
DV_V = {"अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ं": "n", "ः": "h"}
DV_S = {"ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "e"}
def roman(x):
    out, vowel, hi = [], False, False   # vowel: the last consonant still carries its built-in "a", which Hindi drops at a word's end
    for ch in mlfix(x):
        if ch in ML_C or ch in DV_C: out.append(("a" if vowel else "") + (ML_C.get(ch) or DV_C[ch])); vowel, hi = True, ch in DV_C
        elif ch in ML_S or ch in DV_S: out.append(ML_S.get(ch) or DV_S[ch]); vowel = False
        elif ch in ("്", "्"): vowel = False
        else: out.append(("a" if vowel and (not hi or ch in DV_V) else "") + (ML_V.get(ch) or DV_V.get(ch) or ch)); vowel = False
    return "".join(out) + ("a" if vowel and not hi else "")
def pkey(w):
    w = re.sub(r"[^a-z]", "", roman(w.lower()))
    for a, b in (("nr", "nt"), ("chh", "ch"), ("aa", "a"), ("ee", "i"), ("oo", "u"), ("ou", "u"), ("kh", "k"), ("gh", "g"), ("jh", "j"), ("th", "t"),
                 ("dh", "d"), ("ph", "f"), ("bh", "b"), ("sh", "s"), ("zh", "l"), ("w", "v"), ("z", "s"), ("ck", "k"), ("q", "k"), ("y", "i")):
        w = w.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", re.sub(r"(ch|sh|ng|nj)\1+", r"\1", w))    # "chechchi" and "chechi" are one name
def skel(k): return k[:1] + re.sub(r"[aeiou]", "", k[1:])
def words_of(x): return re.findall(f"[a-z]+|[ഀ-ൿ‌‍]+|[{DV}]+", mlfix(x.lower()))
NOT_NAME = tuple(pkey(w) for w in ("ayak", "ayach", "kodu", "rupa", "rupe", "rupi", "send", "transf", "pais", "balan", "chey", "venam", "please"))
def name_words(x):   # the words of a request that could be a name: no numbers, amounts or "send"
    out = []
    for w in words_of(x):
        k = pkey(w)
        if len(k) < 3 or w in STOP or w in EN or w in MN or w in MULT or w in YES or w in NO or k.startswith(NOT_NAME): continue
        if re.search(r"[ഀ-ൿ]", w) and (has(w, SEND) or ml_amount(w) is not None): continue
        if w in HI_SKIP or (DV_RE.search(w) and has(w, SEND)): continue
        out.append(k)
    return out
def match_mine(x, pool):
    """The user's own contacts best matching what was said, in English, Malayalam or Manglish; [] if none is close."""
    mob = re.search(r"\b\d{10}\b", x)
    if mob: return [c for c in pool if c["mobile"] == mob.group()]
    q = name_words(x)
    def fit(k, w):
        if k == w: return 3
        if len(k) >= 3 and w.startswith(k): return 2                 # "ammakku" (to Amma) starts with "ama"
        if len(skel(k)) >= 2 and skel(k) == skel(w): return 2           # vowels heard differently: Joseph / Josaph
        return 1 if len(k) >= 4 and difflib.SequenceMatcher(None, k, w).ratio() >= 0.8 else 0
    best, out = 1, []
    for c in pool:
        s = sum(max((fit(k, w) for w in q), default=0) for k in c["keys"])
        if s > best: best, out = s, [c]
        elif s == best and s > 1: out.append(c)
    return out
def find(P, x):   # the user's own phone contacts first, then the demo directory; a mobile number only matches itself
    mine = MINE.get(P["mobile"]); x = join_numbers(x); m = mobile_in(x)
    if m: return [c for c in mine or [] if c["mobile"] == m] or ([DIR_MOB[m]] if m in DIR_MOB else [])
    return (match_mine(x, mine) if mine else []) or match(x)
def find_in(x, pool): return match_mine(x, pool) if pool and pool[0]["mine"] else match(x, pool, city=True)

DIGIT_W = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9"}
_DW = r"(?:(?:double|triple)\s+)?(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)\b"
DIGIT_RUN = re.compile(rf"\b{_DW}(?:[\s,-]+{_DW}){{6,}}", re.I)
def join_numbers(x):
    """A phone number said or written in pieces becomes one: "98476 54321", "+91 98476-54321", "nine eight four seven ..."."""
    def words(m):
        out, k = [], 1
        for w in re.findall(r"[a-z]+", m.group().lower()):
            if w in ("double", "triple"): k = 2 if w == "double" else 3
            else: out.append(DIGIT_W[w] * k); k = 1
        return "".join(out)
    def glue(m):
        g = re.findall(r"\d+", m.group())
        for i in range(len(g)):
            for j in range(i + 1, len(g) + 1):
                p = phone10("".join(g[i:j])) if len("".join(g[i:j])) in (10, 11, 12) else ""
                if p: return " ".join(g[:i] + [p] + g[j:])
        return m.group()
    return re.sub(r"\+?\d+(?:[\s-]+\d+)+", glue, DIGIT_RUN.sub(words, x))
def mobile_in(x):
    m = re.search(r"(?<!\d)[6-9]\d{9}(?!\d)", x or ""); return m.group() if m else ""

UNSURE = -1
def ml_amount(x):
    """Malayalam/Manglish number words added up. None if there are none, UNSURE if a word looks like a number but is not
    understood. Units (1-9) count only next to a bigger number: "onnu"/"ഒന്ന്" is also a polite filler ("onnu ayakkamo")."""
    for k, v in CHILLU.items(): x = x.replace(k, v)
    x = x.replace("‍", "").replace("‌", ""); big = small = 0
    for w in re.findall(r"[a-z]+|[ഀ-ൿ]+", x):
        if w in HI_NUM or w in HI_MULT: continue          # Hindi, not Manglish: "pandrah" (15) is not a misheard "panthrandu"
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

def hi_amount(x):
    """Hindi and Hinglish number words added up ("ढाई हजार" = 2500, "teen sau pachaas" = 350); None if there are none.
    Words that also mean something else ("bhej do", "ek baar", Priya Das) count only before sau, hazaar, lakh or rupaye."""
    ws = re.findall(f"[a-z]+|[{DV}]+", x); cur = tot = add = 0; seen = False
    for i, w in enumerate(ws):
        nxt = ws[i + 1] if i + 1 < len(ws) else ""
        if w in HI_HALF: add = HI_HALF[w]; continue
        v = HI_FRAC.get(w) or HI_NUM.get(w)
        if v is not None:
            if (w in HI_AMBIG and nxt not in HI_MULT and nxt not in RUPEE) or (w in HI_FRAC and nxt not in HI_MULT): continue
            cur += v + add; add = 0; seen = True
        elif w in HI_MULT:
            if HI_MULT[w] == 100: cur = (cur or 1) * 100
            else: tot += (cur or 1) * HI_MULT[w]; cur = 0
            seen = True
    return int(round(tot + cur)) if seen else None

def amount(x):
    """Rupees in what was said, or None when there is no amount or it is unclear (then Vaani asks instead of guessing)."""
    x = re.sub(r"\b\d{10}\b", " ", mlfix(x.lower()))
    m = re.search(f"(\\d[\\d,]*)(?:\\s*(hundred|thousand|lakhs?|k|sau|hazaa?r|hajaa?r|laakh|सौ|हजार|लाख)(?![a-z{DV}]))?", x)   # "500", "5 हजार"
    if m: return int(m.group(1).replace(",", "")) * (MULT.get(m.group(2)) or HI_MULT.get(m.group(2)) or 1)
    ml = ml_amount(x)
    if ml is not None: return None if ml == UNSURE else ml
    hi = hi_amount(x)
    if hi is not None: return hi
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
    where = c["city"] or ("phone contact", "ഫോൺ കോൺടാക്റ്റ്", "फ़ोन कॉन्टैक्ट")[LI[l]]
    return ("{n}, {w}, mobile ending {d}", "{n}, {w}, മൊബൈൽ {d}-ൽ അവസാനിക്കുന്നു", "{n}, {w}, मोबाइल नंबर {d} पर खत्म")[LI[l]].format(n=c["name"], w=where, d=c["mobile"][-4:])
def nf(P): return "notfound_mine" if MINE.get(P["mobile"]) else "notfound"

# ---------- UPI: who a number belongs to, and the rail that moves the money (upi.py) ----------
RAIL = upi.make_rail(registry=lambda m: DIR_MOB[m]["name"] if m in DIR_MOB else None)   # the sandbox knows the directory's names
PAYEES = {}
def payer_vpa(P): return f"{P['mobile']}@{RAIL.handle}"   # the user's own UPI ID: the one their payments are sent from
def lookup(handle):
    """The rail's answer for a mobile number or UPI ID (a Payee, or None: not on UPI), kept 10 minutes. Raises upi.UPIError."""
    hit = PAYEES.get(handle)
    if hit and hit[0] > now(): return hit[1]
    p = RAIL.resolve(handle)
    if len(PAYEES) > 5000: PAYEES.clear()
    PAYEES[handle] = (now() + 600, p); return p
def bank_name(c):   # the name registered at the bank behind a contact's number; "" if there is none or UPI is unreachable
    try: p = lookup(c["mobile"])
    except upi.UPIError: return ""
    return p.name if p else ""
def paid_name(c):   # who the PIN prompt and the receipt name: the bank's name once UPI has said it, else the contact's own
    return (c.get("mine") or c.get("owner")) and bank_name(c) or c["name"]
def same_person(saved, registered):   # "Ammu Chechi" and "Ammu Krishnan" share a name; "Electricity Office" and "Ravi Kumar" do not
    a, b = {pkey(w) for w in words_of(saved)}, {pkey(w) for w in words_of(registered)}
    return any(x == y or (min(len(x), len(y)) >= 3 and (x.startswith(y) or y.startswith(x))) for x in a for y in b)
def upi_contact(P, m):
    """A number outside the user's contacts and the directory: ask UPI whose it is, and save it as a UPI payee.
    Returns (contact, None), or (None, the reply key saying why not)."""
    if m == P["mobile"]: return None, "upi_self"
    try: p = lookup(m)
    except upi.UPIError: return None, "upi_down"
    if not p: return None, "upi_none"
    cid = mine_id(P["mobile"], m)
    if cid not in CBY and len(MINE.get(P["mobile"], [])) >= MAX_MINE: return None, "upi_full"
    name = p.name or f"Mobile {m[:5]} {m[5:]}"   # no name registered at the bank: it can still be paid, labelled by its number
    with closing(db()) as c: c.execute("begin immediate"); upsert_contact(c, P["mobile"], cid, name, m, 1, UPI_CAT); c.execute("commit")
    load_mine(P["mobile"]); return CBY[cid], None

# ---------- payment engine ----------
def prepare_transfer(P, contact_id, amt):
    """Validate and create a PENDING transfer. No balance changes."""
    with closing(db()) as c:
        a = c.execute("select * from accounts where id=? and owner_mobile=? and active=1", (P["primary_account"], P["mobile"])).fetchone()
        ct = c.execute("select ct.*, ac.active ac_on from contacts ct join accounts ac on ac.id=ct.account_id where ct.id=?", (contact_id,)).fetchone()
        if not a: return "noacct", None
        if not ct or not ct["active"] or not ct["ac_on"] or (ct["owner"] and ct["owner"] != P["mobile"]): return "notfound", None
        if not isinstance(amt, int) or amt <= 0: return "badamt", None
        if amt > PER_TXN: return "over", None
        if a["balance"] is not None and a["balance"] < amt: return "nobal", None    # None: a real bank keeps the balance and answers Z9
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

def confirm_transfer(P, pend_id, pin, approved=False):
    """PIN (or a verified fingerprint/face) and every check, then UPI moves the money (RAIL.pay), then the ledger
    records UPI's answer. Safe to call twice: a payment UPI has not answered yet is asked about, never sent again."""
    r = authorize(P, pend_id, pin, approved)
    if r["key"] not in ("go", "processing"): return r
    try: res = RAIL.pay(r["order"]) if r["key"] == "go" else RAIL.status(pend_id)
    except NotImplementedError: res = upi.PayResult(upi.FAILED, code="NA", reason="this UPI connection is not set up")
    except Exception as e: res = upi.PayResult(upi.PENDING, reason=str(e)[:200])   # no clear answer: never assume, never pay twice
    return settle(P, pend_id, res, approved)

def rrn_of(c, pend_id):
    r = c.execute("select rrn from transfers where pending_id=?", (pend_id,)).fetchone(); return (r and r["rrn"]) or ""
def authorize(P, pend_id, pin, approved):
    """Everything before the money moves. On success the payment is 'processing' and an order for the rail comes back."""
    with closing(db()) as c:      # who is being paid: asked before taking the database lock, since UPI may take a moment
        ct = c.execute("select ct.mobile from pending_transfers p join contacts ct on ct.id=p.contact_id where p.id=? and p.profile_id=?", (pend_id, P["id"])).fetchone()
    payee = "?"
    if ct:
        try: payee = lookup(ct["mobile"])
        except upi.UPIError: payee = "?"
    c = db()
    try:
        c.execute("begin immediate")
        p = c.execute("select * from profiles where id=?", (P["id"],)).fetchone()
        pend = c.execute("select * from pending_transfers where id=? and profile_id=?", (pend_id, P["id"])).fetchone()
        if not pend: c.execute("rollback"); return {"key": "missing"}
        if pend["status"] == "success": rrn = rrn_of(c, pend_id); c.execute("rollback"); return {"key": "success", "pend": dict(pend), "dup": True, "rrn": rrn}
        if pend["status"] == "processing": c.execute("rollback"); return {"key": "processing"}   # sent already: only ask what happened
        if p["locked_until"] > now(): c.execute("rollback"); return {"key": "locked"}
        if not approved and not RAIL.pin_at_bank and not hmac.compare_digest(hpin(pin or "", p["pin_salt"]), p["pin_hash"]):   # a real bank checks its own UPI PIN
            fails, lock = p["pin_fails"] + 1, 0
            if fails >= MAX_TRIES: fails, lock = 0, now() + LOCK_SECS
            c.execute("update profiles set pin_fails=?, locked_until=? where id=?", (fails, lock, P["id"]))
            audit(c, P["id"], "bad_pin", pend_id); c.execute("commit")
            return {"key": "locked"} if lock else {"key": "badpin", "left": MAX_TRIES - fails}
        c.execute("update profiles set pin_fails=0 where id=?", (P["id"],))
        def end(status, key): c.execute("update pending_transfers set status=? where id=?", (status, pend_id)); c.execute("commit"); return {"key": key}
        if pend["status"] != "pending":
            c.execute("commit"); return {"key": {"cancelled": "cancelled", "failed": "declined"}.get(pend["status"], "expired")}
        if now() > pend["expires_at"]: return end("expired", "expired")
        a = c.execute("select * from accounts where id=? and owner_mobile=? and active=1", (pend["from_account"], P["mobile"])).fetchone()
        b = c.execute("select * from accounts where id=? and active=1", (pend["to_account"],)).fetchone()
        if not a or not b: return end("failed", "notfound")
        if a["balance"] is not None and a["balance"] < pend["amount"]: return end("failed", "nobal")
        used = c.execute("""select coalesce(sum(t.amount),0) from transfers t join accounts s on s.id=t.from_account
            where s.owner_mobile=? and t.status='success' and t.created>=?""", (P["mobile"], day0())).fetchone()[0]
        if used + pend["amount"] > PER_DAY: return end("failed", "daylim")
        if payee == "?": return end("failed", "upi_down")
        if not payee: return end("failed", "notupi")
        c.execute("update pending_transfers set status='processing' where id=?", (pend_id,))
        audit(c, P["id"], "upi_pay", f"{pend_id} {RAIL.key} {payee.vpa}"); c.execute("commit")
        cred = (pin or "") if RAIL.pin_at_bank and not approved else ""
        return {"key": "go", "order": upi.PayOrder(pend_id, payer_vpa(P), payee, pend["amount"], account=pend["from_account"], cred=cred)}
    except Exception as e:
        try: c.execute("rollback")
        except Exception: pass
        return {"key": "failed_internal", "err": str(e)}
    finally: c.close()

def settle(P, pend_id, res, approved=False):
    """Record UPI's answer. SUCCESS: atomic double-entry in Vaani's ledger, with the UPI reference. FAILED: nothing moves.
    PENDING: still 'processing'; asking again later (status) settles it."""
    c = db()
    try:
        c.execute("begin immediate")
        pend = c.execute("select * from pending_transfers where id=? and profile_id=?", (pend_id, P["id"])).fetchone()
        if not pend: c.execute("rollback"); return {"key": "missing"}
        if pend["status"] == "success": rrn = rrn_of(c, pend_id); c.execute("rollback"); return {"key": "success", "pend": dict(pend), "dup": True, "rrn": rrn}
        if pend["status"] != "processing": c.execute("rollback"); return {"key": "declined" if pend["status"] == "failed" else pend["status"]}
        if res.status == upi.PENDING: c.execute("rollback"); return {"key": "processing"}
        if res.status != upi.SUCCESS:
            c.execute("update pending_transfers set status='failed' where id=?", (pend_id,))
            audit(c, P["id"], "upi_declined", f"{pend_id} {res.code} {res.reason}"[:300]); c.execute("commit")
            return {"key": "declined", "code": res.code, "why": res.reason}
        tid, amt = uuid.uuid4().hex, pend["amount"]
        if RAIL.money_in_vaani:                                   # test money: Vaani's ledger is the bank. A real bank has moved it already.
            c.execute("update accounts set balance=balance-? where id=?", (amt, pend["from_account"]))
            c.execute("update accounts set balance=balance+? where id=?", (amt, pend["to_account"]))
        ins(c, "transfers", TR_COLS, (tid, pend_id, pend["from_account"], pend["to_account"], amt, "success", now(), res.rrn))
        if RAIL.money_in_vaani:
            c.execute("insert into ledger_entries(transfer_id,account_id,delta) values(?,?,?)", (tid, pend["from_account"], -amt))
            c.execute("insert into ledger_entries(transfer_id,account_id,delta) values(?,?,?)", (tid, pend["to_account"], amt))
        c.execute("update pending_transfers set status='success' where id=?", (pend_id,))
        c.execute("insert or ignore into beneficiaries values(?,?,?)", (P["id"], pend["contact_id"], now()))
        audit(c, P["id"], "execute", f"{tid} rrn {res.rrn}" + (" passkey" if approved else "")); c.execute("commit")
        return {"key": "success", "pend": dict(pend), "transfer_id": tid, "rrn": res.rrn}
    except Exception as e:
        try: c.execute("rollback")
        except Exception: pass
        return {"key": "failed_internal", "err": str(e)}
    finally: c.close()

def settle_processing(P):   # payments UPI had not answered yet: ask again (before any status is reported)
    with closing(db()) as c: ids = [r[0] for r in c.execute("select id from pending_transfers where profile_id=? and status='processing'", (P["id"],))]
    for pid in ids: confirm_transfer(P, pid, None)

def receipt(P, r, pend_id):
    """What the receipt shows after a payment: the amount, who was paid (their name at the bank), both UPI IDs, the UPI
    reference and the account it came from. Only for a payment UPI answered (paid or declined) or is still answering."""
    if r["key"] not in ("success", "declined", "processing"): return None
    with closing(db()) as c:
        p = c.execute("""select p.amount, p.status, ct.name, ct.mobile, ct.owner, a.label, a.acct_no from pending_transfers p
            join contacts ct on ct.id=p.contact_id join accounts a on a.id=p.from_account where p.id=? and p.profile_id=?""", (pend_id, P["id"])).fetchone()
        if not p: return None
        rrn = rrn_of(c, pend_id)
    hit = PAYEES.get(p["mobile"]); payee = hit[1] if hit else None
    return {"status": r["key"], "amount": p["amount"], "to": paid_name(dict(p, mine=0)), "to_vpa": payee.vpa if payee else "",
            "bank": payee.bank if payee else "", "rrn": rrn, "from": p["label"], "masked": mask(p["acct_no"]), "vpa": payer_vpa(P), "at": now()}

def my_balance(P):
    """The main account: its name, number and balance, from the payer's bank. Balance None: the bank needs the UPI PIN."""
    with closing(db()) as c: r = c.execute("select label, acct_no from accounts where id=?", (P["primary_account"],)).fetchone()
    try: bal = bank().balance(P["mobile"], P["primary_account"])
    except (upi.UPIError, NotImplementedError): bal = None
    return {"label": r["label"] if r else "", "acct_no": r["acct_no"] if r else "", "balance": bal}
def bal_say(P, l):
    b = my_balance(P)
    return t("bal", l, acct=b["label"], a=f"{b['balance']:,}") if b["balance"] is not None else t("bal_bank", l, acct=b["label"])
def result_say(P, r, l):
    k = r["key"]
    if k == "success":
        p = r["pend"]
        with closing(db()) as c: n = paid_name(dict(c.execute("select name, mobile, owner, 0 as mine from contacts where id=?", (p["contact_id"],)).fetchone()))
        b = my_balance(P)["balance"]
        if b is None: return t("success_bank", l, a=f"{p['amount']:,}", n=n, r=(r.get("rrn") or "")[-4:])
        return t("success_ref" if r.get("rrn") else "success", l, a=f"{p['amount']:,}", n=n, b=f"{b:,}", r=(r.get("rrn") or "")[-4:])
    if k == "declined":
        why = WHY.get(r.get("code"), (r.get("why") or "no reason was given", "ബാങ്ക് കാരണം പറഞ്ഞില്ല", "बैंक ने कोई कारण नहीं बताया"))
        return t2("declined", l, lambda L: {"why": why[LI[L]]})
    if k == "notupi": return t("failed", l, r=t(k, l))
    if k in ("processing", "upi_down"): return t(k, l)
    if k == "badpin": return t("badpin", l, k=r["left"])
    if k in ("over", "daylim"): return t("failed", l, r=t(k, l, lim=PER_TXN if k == "over" else PER_DAY))
    if k in ("nobal", "notfound", "badamt", "noacct"): return t("failed", l, r=t(k, l))
    if k in ("locked", "expired", "cancelled", "missing"): return t(k, l)
    return t2("failed", l, lambda L: {"r": ("a system error. Nothing was sent.", "സിസ്റ്റം പിശക്. പണം അയച്ചില്ല.", "सिस्टम में गड़बड़ी। पैसे नहीं भेजे गए।")[LI[L]]})
def history(P, l, n=3, status_only=False):
    with closing(db()) as c:
        rows = c.execute("""select p.amount, p.status, ct.name from pending_transfers p join contacts ct on ct.id=p.contact_id
            where p.profile_id=? and (p.status!='pending' or p.expires_at>?) order by p.created desc limit ?""", (P["id"], now(), n)).fetchall()
    if not rows: return t("nostatus" if False else "nohist", l)
    word = {"success": ("successful", "വിജയിച്ചു", "सफल"), "cancelled": ("cancelled", "റദ്ദാക്കി", "रद्द"), "failed": ("failed", "പരാജയപ്പെട്ടു", "असफल"),
            "expired": ("expired", "കാലഹരണപ്പെട്ടു", "समय खत्म"), "pending": ("waiting for PIN", "പിൻ കാത്തിരിക്കുന്നു", "पिन का इंतज़ार"),
            "processing": ("waiting for the bank", "ബാങ്കിന്റെ മറുപടി കാത്തിരിക്കുന്നു", "बैंक के जवाब का इंतज़ार")}
    w = lambda s, L: word[s][LI[L]]
    one = {"ml": "{n}-ന് {a} രൂപ, {s}", "hi": "{n} को {a} रुपये, {s}"}
    if status_only: r = rows[0]; return t2("status", l, lambda L: {"a": r["amount"], "n": r["name"], "s": w(r["status"], L)})
    return t2("hist", l, lambda L: {"i": "; ".join(one.get(L, "{a} rupees to {n}, {s}").format(n=r["name"], a=r["amount"], s=w(r["status"], L)) for r in rows)})

# ---------- the conversation ----------
def new_sess(P): return dict(state="IDLE", lang=P["lang"], fails=0, menu=False, pool=[], cands=[], contact=None, amt=None, pend=None, last="")
def reset_flow(s): cancel_pending(s["pend"]); s.update(state="IDLE", pool=[], cands=[], contact=None, amt=None, pend=None, want="")

def resolve(s, P, found, amt, num=False, asked=""):
    l = s["lang"]; s["amt"] = amt
    if not found: s.update(state="IDLE"); return t(nf(P), l)
    if len(found) == 1:
        s.update(state="VERIFY", contact=found[0], pool=[], cands=[]); c = found[0]; l4 = c["mobile"][-4:]
        u = bank_name(c) if c["mine"] or num else ""          # the name at the bank: said before any money moves
        if u and asked and not same_person(asked, u):         # "send to Ramesh", then a number that is someone else's
            return t("upi_asked", l, n=asked, u=u, l=l4)
        if u and c["mine"] and c["category"] != UPI_CAT:
            return t("upi_mine" if same_person(c["name"], u) else "upi_diff", l, n=c["name"], u=u, l=l4)
        if u: return t("upi_num", l, u=u, c=f", {c['city']}" if c["city"] else "", l=l4)
        if num and c["mine"] and c["category"] == UPI_CAT: return t("upi_unnamed", l, l=l4)   # on UPI, but no name to read back
        if c["mine"]: return t("found_mine", l, n=c["name"], l=l4)
        return t("found", l, n=c["name"], c=c["city"], l=l4)
    if len(found) <= 3:
        s.update(state="PICK", cands=found, pool=found)
        return t2("pick", l, lambda L: {"o": "; ".join(f"{i+1}: {desc(c, L)}" for i, c in enumerate(found))})
    s.update(state="NARROW", pool=found[:200]); return t("narrow", l, k=len(found))

def payee_step(s, P, text, amt):   # a name, or a mobile number that may be new: then UPI says whose it is
    found, m = find(P, text), mobile_in(join_numbers(text))
    if not found and m:
        c, why = upi_contact(P, m)
        if not c: s.update(state="IDLE"); return t(why, s["lang"], l=m[-4:])
        found = [c]
    if not found and name_words(text): return ask_number(s, P, text, amt)
    return resolve(s, P, found, amt, num=bool(m))

def asked_name(text):   # the name in "send 500 to Ramesh", as said: "Ramesh"
    keep = set(name_words(text))
    return " ".join(w if re.search(r"[^\x00-\x7f]", w) else w.capitalize() for w in words_of(text) if pkey(w) in keep)[:40]
def ask_number(s, P, text, amt):   # not in the contacts: ask for their number instead of giving up
    s.update(state="ASK_NUMBER", amt=amt, want=asked_name(text), pool=[], cands=[], contact=None, tries=0)
    return t("ask_num", s["lang"], n=s["want"]) if s["want"] else t("ask_num_who", s["lang"])
def number_step(s, P, text, low, w):
    """Vaani asked for the mobile number of someone not in the contacts. Ten digits: UPI says whose number it is, and the
    page shows their UPI ID before any money moves. Returns None when the answer was something else entirely."""
    l, m = s["lang"], mobile_in(text)
    if m:
        want, found = s.pop("want", ""), find(P, m)              # a number already in the contacts keeps its saved name
        if not found:
            c, why = upi_contact(P, m)
            if not c: s.update(state="IDLE"); return t(why, l, l=m[-4:])
            found = [c]
        return resolve(s, P, found, s["amt"], num=True, asked=want)
    d = re.sub(r"\D", "", low)
    if yes_no(w)[1] and not d: reset_flow(s); s.pop("want", None); return t("cancelled", l)
    if not d and (sends(low) or has(low, BAL + HIST + STATUS + EMERG)): s.update(state="IDLE"); s.pop("want", None); return None
    s["tries"] = s.get("tries", 0) + 1
    if s["tries"] > 2: reset_flow(s); s.pop("want", None); return t("cancelled", l)
    if d: return t("ask_num_again", l, k=len(d))
    return t("ask_num", l, n=s["want"]) if s.get("want") else t("ask_num_who", l)

def payee_card(s):
    """Who Vaani is about to pay, for the page to show while she asks: the saved name, the name at the bank once UPI has
    answered, their UPI ID, and the last four digits she reads out. 'differs' flags a phone contact the bank names otherwise."""
    c = s.get("contact")
    if s["state"] not in ("VERIFY", "ASK_AMOUNT", "PIN") or not c: return None
    hit = PAYEES.get(c["mobile"]); p = hit[1] if hit else None
    bank, mine = (p.name if p else ""), bool(c.get("mine")) and c.get("category") != UPI_CAT
    return {"name": c["name"], "bank_name": bank, "vpa": p.vpa if p else "", "bank": p.bank if p else "", "last4": c["mobile"][-4:],
            "city": c.get("city") or "", "mine": mine, "differs": bool(bank) and mine and not same_person(c["name"], bank), "amount": s.get("amt")}

def make_pending(s, P, c, amt):
    err, pend = prepare_transfer(P, c["id"], amt)
    if err: reset_flow(s); return t("failed", s["lang"], r=t(err, s["lang"], lim=PER_TXN if err == "over" else PER_DAY))
    s.update(state="PIN", contact=c, amt=amt, pend=pend["id"], pool=[], cands=[])
    return t("confirm_bio" if has_passkey(P["mobile"]) else "confirm_pay", s["lang"], a=f"{amt:,}", acct=pend["acct"], n=paid_name(c))

LANG_SAID = {"ml": r"malayalam|manglish|മലയാളം|मलयालम", "hi": r"hindi|hinglish|हिंदी|हिन्दी|हिंग्लिश|ഹിന്ദി",
             "en": r"\benglish|ഇംഗ്ലീഷ്|इंग्लिश|अंग्रेजी|angrezi|angreji"}
# ---------- Claude (claude_ai.py): unclear sentences, and payment requests that tell a story ----------
CLAUDE_KEY = contextvars.ContextVar("claude_key", default="")   # this turn's key: the phone's, else the server's
def ask_claude(text, l):
    key = CLAUDE_KEY.get()
    return claude_ai.understand(text, LANG_NAME[l][0], key) if key else None
def scam_reply(s, u, l): reset_flow(s); return t("scam_" + (u.kind if u.kind in SCAM_KINDS else "story"), l)
def claude_retry(s, P, text, l):
    """Vaani's rules did not understand: ask Claude what was meant, and answer as if that plain command had been said
    (so the read-back, limits and PIN all still apply). None when Claude cannot help."""
    if s.get("via_claude"): return None
    u = ask_claude(text, l)
    if not u: return None
    if u.scam: return scam_reply(s, u, l)
    cmd = u.command()
    if not cmd: return None
    s["via_claude"] = True
    try: return step(s, P, cmd, 1.0)
    finally: s.pop("via_claude", None)

def step(s, P, text, conf):
    l = s["lang"] = P["lang"]; text = join_numbers(mlfix((text or "").strip()))
    yesno_word = s["state"] in ("VERIFY", "HELP_CONFIRM") and set(toks(text.lower())) & (YES | NO)
    if not text or (conf < 0.6 and not (yesno_word and conf >= 0.3)):   # noise or silence; a short "yes" often scores low
        s["fails"] += 1
        if s["fails"] >= 2: s["menu"] = True; return t("numbers", l)
        return t("noheard", l)
    s["fails"] = 0; low = text.lower(); w = set(toks(low))
    said = {k: max((m.start() for m in re.finditer(p, low)), default=-1) for k, p in LANG_SAID.items()}
    new = max(said, key=said.get) if max(said.values()) >= 0 else None   # the language named last: "from English to Hindi"
    if new and has(low, LANGW):                                    # explicit: "change language to Malayalam", "Hindi mein baat karo"
        old, P["lang"] = P["lang"], new; s["lang"] = new         # Hinglish, Manglish: mixed speech; one language: Vaani also listens in it
        mix = re.search(r"hinglish|manglish|हिंग्लिश", low) or (P["speak"] == "mixed" and (new != "en" or old == "ml"))
        P["speak"] = "mixed" if mix else new     # a Hinglish speaker asking for English replies is then heard in English, not Malayalam
        with closing(db()) as c: c.execute("update profiles set lang=?, speak=? where id=?", (P["lang"], P["speak"], P["id"]))
        return t("lang_" + new, P["lang"])
    if new and len(w) <= 3:                                        # just a language name: keep the language chosen at sign-up
        return t2("lang_keep", l, lambda L: {"ln": LANG_NAME[l][LI[L]]})
    if (k := scam_kind(low)): reset_flow(s); return t("scam_" + k, l)
    if not s.get("via_claude") and sends(low) and claude_ai.storylike(low) and (u := ask_claude(text, l)) and u.scam:
        return scam_reply(s, u, l)                                 # a payment request with a story that sounds like fraud
    if has(low, CANCEL): reset_flow(s); s.pop("want", None); return t("cancelled", l)
    if has(low, REPEAT) and s["last"]: return s["last"]
    st = s["state"]
    if st == "ASK_NUMBER":
        r = number_step(s, P, text, low, w)
        if r is not None: return r
        st = s["state"]
    if st == "PIN":
        a = amount(low)
        if a and a != s["amt"] and not re.fullmatch(r"[\d\s,]+", low.strip()):   # a bare number could be a spoken PIN
            cancel_pending(s["pend"]); return make_pending(s, P, s["contact"], a)
        return t("pinvoice", l)                                   # PIN is never taken by voice
    if st == "VERIFY":
        if sends(low):                                            # "send 100 to Priya" while confirming Ashok: start again
            found = find(P, text)
            if found and s["contact"]["id"] not in {c["id"] for c in found}: reset_flow(s); return resolve(s, P, found, amount(low))
        yes, no = yes_no(w); yes = yes or (sends(low) and not no)       # "don't send" / "mat bhejo" is a no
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
                if w & o: return resolve(s, P, [s["cands"][i]], s["amt"])
        d4 = re.search(r"\b\d{4}\b", low)
        if d4: f = [c for c in s["pool"] if c["mobile"].endswith(d4.group())]
        else: f = find_in(text, s["pool"])
        if not f: return t("narrow", l, k=len(s["pool"])) if st == "NARROW" else t2("pick", l, lambda L: {"o": "; ".join(f"{i+1}: {desc(c, L)}" for i, c in enumerate(s["cands"]))})
        return resolve(s, P, f, s["amt"])
    if st == "HELP_CONFIRM":
        yes, no = yes_no(w)
        if yes and not no: s["state"] = "IDLE"; return t("emerg_call", l, n=P["emerg_name"])
        if no and not yes: reset_flow(s); return t("cancelled", l)
        return t("yesno", l)
    if st in ("IDLE", "ASK_PAYEE") and has(low, BYE) and len(w) <= 5:   # "thank you", "bye": the page goes back to waiting for "Hey Vaani"
        reset_flow(s); s["bye"] = True; return t("bye", l)
    sending = sends(low)
    if s["menu"] and not (sending or has(low, BAL + HIST)):       # numbered menu after repeated noise
        s["menu"] = False
        if w & ORD[0]: s["show"] = "balance"; return bal_say(P, l)
        if w & ORD[1]: s["state"] = "ASK_PAYEE"; return t("askpayee", l)
        if w & ORD[2]: s["show"] = "history"; return history(P, l)
    s["menu"] = False
    if st == "ASK_PAYEE": return payee_step(s, P, text, s["amt"])
    if has(low, EMERG) or (has(low, HELP) and not sending):
        if not P["emerg_name"]: return t("emerg_none", l)
        s["state"] = "HELP_CONFIRM"; return t("emerg_ask", l, n=P["emerg_name"])
    if has(low, STATUS): settle_processing(P); s["show"] = "history"; return history(P, l, status_only=True)
    if has(low, HIST): s["show"] = "history"; return history(P, l)
    if sending:                                                   # before balance: "500 paisa ayakkanam" is a payment
        found = find(P, text)
        if not found and mobile_in(text): return payee_step(s, P, text, amount(low))
        if not found:
            if re.search(r"\bto\b|kku|ക്ക്|inu|ന്|\bko\b|को", low) or qtok(text) or name_words(text): return ask_number(s, P, text, amount(low))
            s.update(state="ASK_PAYEE", amt=amount(low)); return t("askpayee", l)
        return resolve(s, P, found, amount(low), num=bool(mobile_in(text)))
    if has(low, BAL): s["show"] = "balance"; return bal_say(P, l)
    if has(low, ADDC): s["show"] = "contacts"; return t("addc", l)
    if has(low, FIND):
        found = find(P, text)
        if not found: return t(nf(P), l)
        if len(found) > 3: s["pool"] = found[:200]; return t("narrow", l, k=len(found))
        return t2("contacts", l, lambda L: {"o": "; ".join(desc(c, L) for c in found)})
    return claude_retry(s, P, text, l) or t("unknown", l)

# ---------- fingerprint or face: passkeys (WebAuthn) ----------
# The phone checks the fingerprint or face itself and signs this payment's one-time challenge with a key that never leaves
# the device; Vaani only keeps the public key and checks the signature. Vaani never sees a fingerprint or a face.
# Challenges are signed tickets (no server memory), so this also works when each request reaches a different server copy.
def b64u(x): return base64.urlsafe_b64decode(x + "=" * (-len(x) % 4))
def b64e(b): return base64.urlsafe_b64encode(b).decode().rstrip("=")
def ticket(mobile, purpose, ttl=300):
    ch = b64e(secrets.token_bytes(32)); body = f"{mobile}|{purpose}|{ch}|{int(now()) + ttl}"
    return ch, f"{body}|{sign(body)}"
def ticket_challenge(tk, mobile, purpose):
    p = (tk or "").split("|")
    if len(p) != 5 or not p[3].isdigit() or not hmac.compare_digest(p[4], sign("|".join(p[:4]))): return None
    return p[2] if p[0] == mobile and p[1] == purpose and int(p[3]) > now() else None
def site(request):   # this page's origin and its passkey site name ("localhost", "vaani-say-it-pay-it.vercel.app")
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    return f"{proto}://{host}", host.split(":")[0]
def client_ok(cd, typ, challenge, origin):
    try: d = json.loads(cd)
    except ValueError: return False
    return d.get("type") == typ and d.get("challenge") == challenge and d.get("origin") == origin
def auth_ok(ad, rp_id):   # signed for this site, with the user present (0x01) and verified by fingerprint, face or device lock (0x04)
    return len(ad) >= 37 and hmac.compare_digest(ad[:32], hashlib.sha256(rp_id.encode()).digest()) and ad[32] & 0x05 == 0x05
def passkey_ids(mobile):
    with closing(db()) as c: return [r[0] for r in c.execute("select cred_id from passkeys where mobile=?", (mobile,))]
def has_passkey(mobile): return bool(passkey_ids(mobile))

init()   # here, once everything the contacts need (sound-keys) is defined

# ---------- API ----------
class Mob(BaseModel): mobile: str
class Verify(BaseModel): mobile: str; otp: str
class Reg(BaseModel):
    name: str; lang: str = "en"; speak: str = "mixed"; rate: float = 1.0; primary_account: str; pin: str = ""; emerg_name: Optional[str] = None; emerg_mobile: Optional[str] = None
class Settings(BaseModel): lang: Optional[str] = None; speak: Optional[str] = None; rate: Optional[float] = None
class Say(BaseModel): text: str; lang: str = "en"; rate: float = 1.0
class Turn(BaseModel): text: str = ""; confidence: float = 1.0; start: bool = False; first: bool = False
class Prep(BaseModel): contact_id: int; amount: int
class Conf(BaseModel): pending_id: str; pin: str
class Canc(BaseModel): pending_id: str
class PhoneContact(BaseModel): name: str = ""; tel: List[str] = []
class MyContacts(BaseModel): contacts: List[PhoneContact]
class PkReg(BaseModel): ticket: str; id: str; client_data: str; auth_data: str; public_key: str; alg: int
class PkPay(BaseModel): pending_id: str; ticket: str; id: str; client_data: str; auth_data: str; signature: str

def who(tok, need_profile=True):
    u = token_mobile(tok)
    if not u: raise HTTPException(401, "Please log in again.")
    if RAIL.money_in_vaani: ensure_accounts(u)             # this server copy may not have made this number's test accounts yet
    with closing(db()) as c: p = c.execute("select * from profiles where mobile=?", (u,)).fetchone()
    if need_profile and not p: raise HTTPException(403, "Please finish registration first.")
    return u, (dict(p) if p else None)
def sess(P): 
    s = S.get(P["id"])
    if not s: s = S[P["id"]] = new_sess(P)
    return s
def accts(mobile):
    """The accounts this mobile can pay from, as the payer's bank lists them (PayerBank.accounts). A real bank's accounts
    are also noted in Vaani's accounts table, without a balance (the bank keeps that), so payments can refer to them."""
    got = bank().accounts(mobile)
    if not RAIL.money_in_vaani and got:
        with closing(db()) as c:
            c.execute("begin immediate")
            for a in got:
                c.execute("""insert into accounts(id,kind,owner_mobile,holder,label,acct_no,balance,active) values(?,?,?,?,?,?,null,1)
                    on conflict(id) do update set label=excluded.label""", (a.ref, "bank", mobile, "", a.label, f"{mobile}:{a.ref}:{a.masked}"))
            c.execute("commit")
    return [{"id": a.ref, "label": a.label, "masked": a.masked, "balance": a.balance, "bank": a.bank} for a in got]
def out(s, P, msg, **extra):
    en = EN_OF.get(msg) or (s.get("last_en") if msg == s.get("last") else None)   # "repeat" says the last reply again
    s["last"], s["last_en"] = msg, en; b = my_balance(P)
    pend = None
    if s["pend"]: pend = {"id": s["pend"], "amount": s["amt"], "to": paid_name(s["contact"])}
    return {"say": msg, "say_en": en, "lang": s["lang"], "state": s["state"], "balance": b["balance"], "account": b["label"], "pending": pend,
            "needs_pin": s["state"] == "PIN", "bio": has_passkey(P["mobile"]), "end": s.pop("bye", False), "show": s.pop("show", None), "payee": payee_card(s),
            "carry": export_state(P["mobile"]), **extra}

def valid_mobile(m): return bool(re.fullmatch(r"\d{10}", m or ""))
API_LOCK = asyncio.Lock()      # one API request at a time per server copy, so SQLite never sees two writers at once
SLOW_OR_STATELESS = {"/api/stt", "/api/tts", "/api/health", "/api/engines", "/api/claude/check"}   # speech calls can take seconds: not queued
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
def send_otp(b: Mob):
    """Sends the sign-in code (otp.py). In the demo no SMS goes out, and the answer carries the code for the page to show."""
    if not valid_mobile(b.mobile): raise HTTPException(400, "Please enter a 10-digit mobile number.")
    sent = OTP_SENDER.send(b.mobile)
    note = f"Demo: no SMS is sent. The code is {sent.demo_code}." if sent.demo_code else f"A code was sent by SMS to {sent.to}."
    return {"sent": True, "to": sent.to, "demo_code": sent.demo_code, "note": note, **OTP_SENDER.describe()}
@app.post("/api/auth/verify")
def verify(b: Verify):
    if not valid_mobile(b.mobile) or not OTP_SENDER.check(b.mobile, b.otp):
        with closing(db()) as c: audit(c, None, "otp_fail", b.mobile)
        raise HTTPException(400, "That code is not correct." + (f" The demo code is {otp.DemoOtp.CODE}." if not OTP_SENDER.real_sms else ""))
    tok = make_token(b.mobile)
    with closing(db()) as c: p = c.execute("select name,lang,speak,rate from profiles where mobile=?", (b.mobile,)).fetchone()
    return {"token": tok, "registered": bool(p), "name": p["name"] if p else (DEMO[b.mobile][0] if b.mobile in DEMO else ""),
            "lang": p["lang"] if p else None, "speak": p["speak"] if p else None, "rate": p["rate"] if p else None, "accounts": accts(b.mobile), "pin_at_bank": RAIL.pin_at_bank,
            "bio": bool(p) and has_passkey(b.mobile), "carry": export_state(b.mobile)}
@app.post("/api/profile/register")
def register(b: Reg, x_token: str = Header(None)):
    mob, p = who(x_token, need_profile=False)
    if p: raise HTTPException(409, "Already registered. Please log in.")
    if RAIL.pin_at_bank: b.pin = secrets.token_hex(16)        # the bank keeps the UPI PIN: Vaani stores none of its own
    elif not re.fullmatch(r"\d{4}", b.pin): raise HTTPException(400, "PIN must be 4 digits.")
    if b.lang not in LANGS or b.speak not in LANGS + ("mixed",) or not b.name.strip(): raise HTTPException(400, "Name and languages are required.")
    if b.primary_account not in [a["id"] for a in accts(mob)]: raise HTTPException(400, "Choose one of your demo accounts.")
    rate = min(1.6, max(0.6, b.rate)); salt, pid = os.urandom(16), uuid.uuid4().hex
    lang = b.speak if b.speak in LANGS else b.lang     # Vaani replies in the language you speak; mixed (Manglish, Hinglish): in lang
    with closing(db()) as c:
        c.execute("insert into profiles(id,mobile,name,lang,pin_salt,pin_hash,primary_account,emerg_name,emerg_mobile,created,speak,rate) values(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (pid, mob, b.name.strip(), lang, salt, hpin(b.pin, salt), b.primary_account, (b.emerg_name or "").strip() or None, (b.emerg_mobile or "").strip() or None, now(), b.speak, rate))
        audit(c, pid, "register", mob)
    return {"ok": True, "name": b.name.strip(), "lang": lang, "speak": b.speak, "rate": rate, "carry": export_state(mob)}
@app.post("/api/profile/settings")
def settings(b: Settings, x_token: str = Header(None)):
    _, P = who(x_token)
    lang, speak, rate = b.lang or P["lang"], b.speak or P["speak"], P["rate"] if b.rate is None else min(1.6, max(0.6, b.rate))
    if lang not in LANGS or speak not in LANGS + ("mixed",): raise HTTPException(400, "Unknown language choice.")
    if speak in LANGS: lang = speak                           # Vaani replies in the language you speak
    with closing(db()) as c: c.execute("update profiles set lang=?, speak=?, rate=? where id=?", (lang, speak, rate, P["id"])); audit(c, P["id"], "settings", f"{lang} {speak} {rate}")
    return {"lang": lang, "speak": speak, "rate": rate, "carry": export_state(P["mobile"])}
@app.get("/api/me")
def me(x_token: str = Header(None)):
    mob, P = who(x_token); b = my_balance(P)
    return {"name": P["name"], "lang": P["lang"], "speak": P["speak"], "rate": P["rate"], "balance": b["balance"], "account": b["label"], "masked": mask(b["acct_no"]), "vpa": payer_vpa(P), "accounts": accts(mob),
            "limits": {"per_payment": PER_TXN, "per_day": PER_DAY}, "engines": engines(), "bio": has_passkey(mob), "my_contacts": len(MINE.get(mob, [])), "upi": RAIL.describe()}
@app.get("/api/contacts/search")
def search(q: str, x_token: str = Header(None)):
    _, P = who(x_token); f = find(P, q); m = mobile_in(join_numbers(q))
    if not f and m:                                      # a new number: UPI says whose it is
        ct, why = upi_contact(P, m)
        if ct: f = [ct]
        elif why == "upi_down": raise HTTPException(503, t(why, "en"))
    def vpa(c): hit = PAYEES.get(c["mobile"]); return hit[1].vpa if hit and hit[1] else ""
    return {"count": len(f), "results": [{"id": c["id"], "name": c["name"], "category": c["category"], "city": c["city"], "mine": c["mine"], "vpa": vpa(c),
                                          "where": c["city"] or ("on UPI" if c["category"] == UPI_CAT else "phone contact"), "last4": c["mobile"][-4:]} for c in f[:8]]}
@app.get("/api/contacts/mine")
def list_mine(x_token: str = Header(None)):
    mob, _ = who(x_token)
    return {"items": [{"id": c["id"], "name": c["name"], "last4": c["mobile"][-4:]} for c in MINE.get(mob, [])], "max": MAX_MINE}
@app.post("/api/contacts/mine")
def add_mine(b: MyContacts, x_token: str = Header(None)):
    """Contacts the user picked on their phone (Contact Picker) or typed in. Only name and one mobile number are kept."""
    mob, P = who(x_token); added = skipped = 0; full = False
    with closing(db()) as c:
        have = {r[0] for r in c.execute("select id from contacts where owner=? and active=1", (mob,))}
        c.execute("begin immediate")
        for pc in b.contacts[:200]:
            name = re.sub(r"\s+", " ", pc.name or "").strip()[:40]; num = next((n for n in map(phone10, pc.tel[:5]) if n), "")
            if not name or not num or num == mob: skipped += 1; continue
            cid = mine_id(mob, num)
            if cid not in have and len(have) >= MAX_MINE: skipped += 1; full = True; continue
            upsert_contact(c, mob, cid, name, num); have.add(cid); added += 1
        audit(c, P["id"], "contacts_add", str(added)); c.execute("commit")
    load_mine(mob)
    return {"added": added, "skipped": skipped, "full": full, "total": len(MINE.get(mob, [])), "carry": export_state(mob)}
@app.get("/api/upi/resolve")
def upi_resolve(handle: str, x_token: str = Header(None)):
    """Who a mobile number or UPI ID belongs to on UPI, before paying: the name registered at their bank."""
    who(x_token); h = phone10(handle) or handle.strip().lower()
    if not (upi.is_mobile(h) or upi.is_vpa(h)): raise HTTPException(400, "Enter a 10-digit mobile number or a UPI ID.")
    try: p = lookup(h)
    except upi.UPIError: raise HTTPException(503, "UPI could not be reached. Please try again in a minute.")
    return {"found": bool(p), "name": p.name if p else "", "vpa": p.vpa if p else "", "bank": p.bank if p else "", **RAIL.describe()}
@app.post("/api/contacts/mine/clear")
def clear_mine(x_token: str = Header(None)):
    mob, P = who(x_token)
    with closing(db()) as c: c.execute("update contacts set active=0, mobile='' where owner=?", (mob,)); audit(c, P["id"], "contacts_clear")
    load_mine(mob)
    return {"total": 0, "carry": export_state(mob)}
@app.post("/api/profile/clear")
def clear_everything(x_token: str = Header(None)):
    """Settings, "Clear all my data": everything this number has in Vaani goes (forget), so the next sign-in starts afresh."""
    mob, _ = who(x_token, need_profile=False)
    at = now(); forget(mob)
    with closing(db()) as c: audit(c, None, "data_cleared", "number ending " + mob[-4:])
    return {"ok": True, "carry": cleared_marker(mob, at)}
@app.post("/api/passkey/options")
def pk_options(request: Request, x_token: str = Header(None)):
    mob, P = who(x_token); _, rp = site(request); ch, tk = ticket(mob, "reg")
    return {"challenge": ch, "ticket": tk, "rp": {"id": rp, "name": "Vaani (test money)"}, "exclude": passkey_ids(mob),
            "user": {"id": b64e(hashlib.sha256(("vaani-user:" + mob).encode()).digest()[:16]), "name": f"{P['name']} (Vaani)", "displayName": P["name"]}}
@app.post("/api/passkey/register")
def pk_register(b: PkReg, request: Request, x_token: str = Header(None)):
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    from cryptography.hazmat.primitives.serialization import load_der_public_key
    mob, P = who(x_token); origin, rp = site(request); ch = ticket_challenge(b.ticket, mob, "reg")
    try:
        cd, ad, cred, key = b64u(b.client_data), b64u(b.auth_data), b64u(b.id), load_der_public_key(b64u(b.public_key))
        n = int.from_bytes(ad[53:55], "big") if len(ad) >= 55 else -1          # the new key's id, inside the signed-by-device data
        ok = bool(ch and client_ok(cd, "webauthn.create", ch, origin) and auth_ok(ad, rp) and ad[32] & 0x40 and ad[55:55 + n] == cred and
                  ((b.alg == -7 and isinstance(key, ec.EllipticCurvePublicKey) and key.curve.name == "secp256r1") or (b.alg == -257 and isinstance(key, rsa.RSAPublicKey))))
    except Exception: ok = False
    if not ok: raise HTTPException(400, "Fingerprint or face set-up could not be checked. Your PIN still works.")
    with closing(db()) as c:
        c.execute("insert or replace into passkeys values(?,?,?,?,?,?)", (b64e(cred), mob, b64e(b64u(b.public_key)), b.alg, int.from_bytes(ad[33:37], "big"), now()))
        audit(c, P["id"], "passkey_add")
    return {"ok": True, "bio": True, "carry": export_state(mob)}
@app.post("/api/passkey/remove")
def pk_remove(x_token: str = Header(None)):
    mob, P = who(x_token)
    with closing(db()) as c: c.execute("delete from passkeys where mobile=?", (mob,)); audit(c, P["id"], "passkey_remove")
    return {"ok": True, "bio": False, "carry": export_state(mob)}
@app.post("/api/pay/passkey_options")
def pay_passkey_options(b: Canc, request: Request, x_token: str = Header(None)):
    mob, P = who(x_token); ids = passkey_ids(mob)
    with closing(db()) as c: p = c.execute("select status, expires_at from pending_transfers where id=? and profile_id=?", (b.pending_id, P["id"])).fetchone()
    if not ids or not p or p["status"] != "pending" or p["expires_at"] < now(): raise HTTPException(400, "Please use your PIN for this payment.")
    _, rp = site(request); ch, tk = ticket(mob, "pay:" + b.pending_id, ttl=120)
    return {"challenge": ch, "ticket": tk, "rp_id": rp, "allow": ids}
def passkey_signed(mob, b, request):
    """True only if one of this user's passkeys signed this payment's challenge, on this site, after a fingerprint/face check."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding
    from cryptography.hazmat.primitives.serialization import load_der_public_key
    origin, rp = site(request); ch = ticket_challenge(b.ticket, mob, "pay:" + b.pending_id)
    try:
        cred = b64e(b64u(b.id))
        with closing(db()) as c: k = c.execute("select * from passkeys where cred_id=? and mobile=?", (cred, mob)).fetchone()
        cd, ad, sig = b64u(b.client_data), b64u(b.auth_data), b64u(b.signature)
        if not (k and ch and client_ok(cd, "webauthn.get", ch, origin) and auth_ok(ad, rp)): return False
        key, data = load_der_public_key(b64u(k["pubkey"])), ad + hashlib.sha256(cd).digest()
        if k["alg"] == -7: key.verify(sig, data, ec.ECDSA(hashes.SHA256()))
        else: key.verify(sig, data, padding.PKCS1v15(), hashes.SHA256())
        count = int.from_bytes(ad[33:37], "big")
        if count and k["sign_count"] and count <= k["sign_count"]: return False      # a copied key: its counter went backwards
        with closing(db()) as c: c.execute("update passkeys set sign_count=? where cred_id=?", (count, cred))
        return True
    except Exception: return False
@app.post("/api/pay/confirm_passkey")
def pay_confirm_passkey(b: PkPay, request: Request, x_token: str = Header(None)):
    mob, P = who(x_token); s = sess(P)
    if not passkey_signed(mob, b, request): raise HTTPException(400, "Fingerprint or face approval could not be checked. Please type your PIN.")
    r = confirm_transfer(P, b.pending_id, None, approved=True); s.update(state="IDLE", pend=None, contact=None, amt=None)
    return out(s, P, result_say(P, r, P["lang"]), ok=r["key"] == "success", result=r["key"], receipt=receipt(P, r, b.pending_id))
@app.post("/api/turn")
def turn(b: Turn, x_token: str = Header(None), x_claude_key: str = Header(None)):
    _, P = who(x_token); s = sess(P); s["lang"] = P["lang"]; CLAUDE_KEY.set(claude_ai.key_for(x_claude_key))
    if b.start: reset_flow(s)   # "What would you like to do today?" closes any question left from before, so a "yes" now cannot confirm an old payment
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
    return out(s, P, result_say(P, r, l), ok=r["key"] == "success", result=r["key"], receipt=receipt(P, r, b.pending_id))
@app.post("/api/pay/cancel")
def pay_cancel(b: Canc, x_token: str = Header(None)):
    _, P = who(x_token); s = sess(P); cancel_pending(b.pending_id); reset_flow(s)
    return out(s, P, t("cancelled", P["lang"]))
@app.get("/api/pay/status")                           # use after a network failure BEFORE retrying
def pay_status(pending_id: str, x_token: str = Header(None)):
    _, P = who(x_token)
    with closing(db()) as c: p = c.execute("select status, amount from pending_transfers where id=? and profile_id=?", (pending_id, P["id"])).fetchone()
    if not p: return {"status": "missing", "say": t("missing", P["lang"])}
    if p["status"] == "processing":                    # UPI had not answered: ask it now, then report
        confirm_transfer(P, pending_id, None)
        with closing(db()) as c: p = c.execute("select status, amount from pending_transfers where id=?", (pending_id,)).fetchone()
    say = history(P, P["lang"], status_only=True)
    return {"status": p["status"], "say": say, "say_en": EN_OF.get(say)}
@app.get("/api/history")
def hist(x_token: str = Header(None)):
    _, P = who(x_token)
    with closing(db()) as c:
        rows = c.execute("""select p.id, p.amount, p.status, ct.name, p.created, t.rrn from pending_transfers p join contacts ct on ct.id=p.contact_id
            left join transfers t on t.pending_id=p.id where p.profile_id=? and p.status!='pending' order by p.created desc limit 10""", (P["id"],)).fetchall()
    return {"items": [dict(r) for r in rows], "say": history(P, P["lang"])}
# ---------- speech: OpenAI Whisper (speech to text) and OpenAI voice (text to speech), keys stay on the server ----------
OPENAI_URL = "https://api.openai.com/v1"
HALLUCINATIONS = {"thank you", "thanks for watching", "you", "bye"}       # Whisper sometimes invents these from silence
def has_key(): return bool(os.environ.get("OPENAI_API_KEY", "").strip())
def engines():
    return {"claude": claude_ai.server_key(), "claude_model": claude_ai.MODEL, "stt": has_key(), "tts": has_key(), "stt_model": os.environ.get("VAANI_STT_MODEL", "whisper-1"), "tts_model": os.environ.get("VAANI_TTS_MODEL", "tts-1"),
            "note": "" if has_key() else "Whisper key not set: using the browser's built-in speech. Set OPENAI_API_KEY to turn Whisper on."}
async def openai_call(path, **kw):
    import httpx
    async with httpx.AsyncClient(timeout=30) as cl:
        return await cl.post(OPENAI_URL + path, headers={"Authorization": "Bearer " + os.environ.get("OPENAI_API_KEY", "").strip()}, **kw)
def stt_prompt(lang="auto"):   # nudges Whisper toward the words Vaani expects: banking words, names, Manglish or Hinglish
    if lang == "hi": return "वाणी बैंकिंग। मेरा बैलेंस कितना है? प्रिया को 500 रुपये भेजो। पिछले लेन-देन। हां, नहीं, कैंसल। " + ", ".join(FIRST[:24]) + "."
    return ("Vaani banking. Balance, send rupees, recent transactions. Priya-kku 500 rupees ayakkanam. Ente balance ethra aanu? Yes, no, cancel. "
            + ", ".join(FIRST[:24]) + ".")
@app.get("/api/engines")
def engines_ep(): return engines()
@app.post("/api/claude/check")
def claude_check(x_token: str = Header(None), x_claude_key: str = Header(None)):
    """Settings -> Claude -> Check key: whether Anthropic accepts the phone's key (or the server's). The key is never kept."""
    who(x_token, need_profile=False)
    ok, detail = claude_ai.check(claude_ai.key_for(x_claude_key))
    return {"ok": ok, "detail": detail, "from": "phone" if (x_claude_key or "").strip() else "server", "model": claude_ai.MODEL}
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
    data = {"model": os.environ.get("VAANI_STT_MODEL", "whisper-1"), "response_format": "json", "temperature": "0", "prompt": stt_prompt(lang)}
    if lang in LANGS: data["language"] = lang      # Hinglish is sent as "hi" (else Whisper may write Hindi in Urdu script); Manglish: detected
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
import mimetypes   # the voice check's runtime: module scripts and WebAssembly need their proper types
mimetypes.add_type("text/javascript", ".mjs"); mimetypes.add_type("application/wasm", ".wasm")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")   # also makes hosts like Vercel bundle the folder
@app.get("/")
def index(): return FileResponse(BASE / "static" / "index.html")
# Installing Vaani as a phone app: the manifest, and a service worker served from the root so it covers the whole site
@app.get("/manifest.webmanifest")
def manifest(): return FileResponse(BASE / "static" / "manifest.webmanifest", media_type="application/manifest+json")
@app.get("/sw.js")
def service_worker(): return FileResponse(BASE / "static" / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})
