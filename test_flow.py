"""Acceptance tests for Vaani v3 (14 mandatory scenarios, safety checks, language preferences, Whisper endpoints). Run: pytest -q"""
import os, tempfile
os.environ["VAANI_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["VAANI_ALLOW_RESET"] = "1"
import pytest, sqlite3
from fastapi.testclient import TestClient
import app as vaani

c = TestClient(vaani.app)
@pytest.fixture(autouse=True)
def fresh(): c.post("/api/reset"); vaani.EXPIRY = 300; vaani.PAYEES.clear()

def login(mob="9000000001", reg=True, lang="en", pin="2468", acct=0, emerg=True):
    r = c.post("/api/auth/verify", json={"mobile": mob, "otp": "1234"}).json(); h = {"x-token": r["token"]}
    if reg and not r["registered"]:
        b = {"name": r["name"], "lang": lang, "primary_account": r["accounts"][acct]["id"], "pin": pin}
        if emerg: b.update(emerg_name="Joseph", emerg_mobile="9000000002")
        assert c.post("/api/profile/register", json=b, headers=h).status_code == 200
    return h
def say(h, text, conf=1.0): return c.post("/api/turn", json={"text": text, "confidence": conf}, headers=h).json()
def pay(h, pend, pin): return c.post("/api/pay/confirm", json={"pending_id": pend, "pin": pin}, headers=h).json()
def me(h): return c.get("/api/me", headers=h).json()
def bal_of(name):
    with vaani.closing(vaani.db()) as d: return d.execute("select a.balance from accounts a join contacts ct on ct.account_id=a.id where ct.name=?", (name,)).fetchone()[0]
def start_pay(h, text="Send 412 rupees to Ashok Kumar"):
    r = say(h, text); assert "Do you want to send" in r["say"], r["say"]
    r = say(h, "yes"); assert r["needs_pin"] and "412" in r["say"] and "PIN" in r["say"], r["say"]; return r["pending"]["id"]

def test_01_new_user_registers_and_selects_account():
    h = login(acct=1); m = me(h)
    assert m["account"] == "Salary" and m["balance"] == 30500 and len(m["accounts"]) == 3
    with vaani.closing(vaani.db()) as d:
        assert d.execute("select count(*) from accounts where kind='demo'").fetchone()[0] == 10
        assert d.execute("select count(*) from contacts").fetchone()[0] == 1000
        p = d.execute("select pin_hash from profiles").fetchone()[0]; assert b"2468" not in p and len(p) == 32   # hashed, not plain
def test_02_returning_user_authenticates():
    login(); r = c.post("/api/auth/verify", json={"mobile": "9000000001", "otp": "1234"}).json(); assert r["registered"] and r["token"]
    assert c.post("/api/auth/verify", json={"mobile": "9000000001", "otp": "0000"}).status_code == 400
    assert c.get("/api/me").status_code == 401
    assert "Welcome back, Lakshmi" in c.post("/api/turn", json={"start": True}, headers={"x-token": r["token"]}).json()["say"]
def test_03_balance_from_database():
    h = login(); assert "12,450" in say(h, "What is my balance?")["say"]
    assert "12,450" in say(h, "Ente account-il ethra paisa undu?")["say"]
def test_04_search_contact_by_voice():
    h = login(); r = say(h, "find Sreejith Nair"); assert "Sreejith Nair, Thrissur" in r["say"]
    assert say(h, "find contact 9847112233")["say"].count("Ashok Kumar") == 1
    assert "not available in the demo directory" in say(h, "find Zzyzx Qwerty")["say"]
def test_05_to_09_full_transfer_412():
    h = login(); pend = start_pay(h); a0 = bal_of("Ashok Kumar")
    assert me(h)["balance"] == 12450 and bal_of("Ashok Kumar") == a0            # 06: nothing moves before the PIN
    r = pay(h, pend, "2468"); assert r["ok"] and "412 rupees to Ashok Kumar was successful" in r["say"] and "12,038" in r["say"]
    assert me(h)["balance"] == 12038 and bal_of("Ashok Kumar") == a0 + 412       # 07: both sides
    assert "412 rupees to Ashok Kumar, successful" in say(h, "last transactions paranju tharamo?")["say"]   # 08
    with vaani.closing(vaani.db()) as d:
        assert d.execute("select sum(delta) from ledger_entries").fetchone()[0] == 0
        assert d.execute("select count(*) from ledger_entries").fetchone()[0] == 2
def test_10_insufficient_balance_stops_transfer():
    h = login(mob="9000000003", acct=1); say(h, "send 3000 to Ashok Kumar"); r = say(h, "yes")
    assert "not enough" in r["say"] and not r["needs_pin"] and me(h)["balance"] == 2100
def test_11_wrong_pin_blocks_then_locks():
    h = login(); pend = start_pay(h); a0 = bal_of("Ashok Kumar")
    r = pay(h, pend, "1111"); assert "not correct" in r["say"] and "2 attempts" in r["say"] and r["needs_pin"]
    pay(h, pend, "1111"); r = pay(h, pend, "1111"); assert "locked" in r["say"]
    assert "locked" in pay(h, pend, "2468")["say"] and me(h)["balance"] == 12450 and bal_of("Ashok Kumar") == a0
def test_12_ambiguous_recipient_asks():
    h = login(); r = say(h, "Priya-kku 412 roopa ayakkanam")
    assert "1: Priya Nair, Kochi, mobile ending 4321" in r["say"] and "Priya Menon" in r["say"] and not r["needs_pin"]
    r = say(h, "one"); assert "Priya Nair in Kochi" in r["say"] and "ends in 4321" in r["say"]
    assert say(h, "yes")["pending"]["amount"] == 412                              # amount from the first sentence is kept
def test_12b_many_matches_ask_to_narrow():
    h = login(); r = say(h, "send 100 to Ashok"); assert "contacts with that name" in r["say"]
    assert "Ashok Kumar" in say(h, "Ashok Kumar Kochi")["say"]
def test_13_cancelled_payment_changes_nothing():
    h = login(); pend = start_pay(h); r = say(h, "cancel"); assert "Cancelled" in r["say"]
    assert me(h)["balance"] == 12450; assert pay(h, pend, "2468")["result"] == "cancelled" and me(h)["balance"] == 12450
def test_14_retry_never_debits_twice():
    h = login(); pend = start_pay(h); pay(h, pend, "2468"); r = pay(h, pend, "2468")
    assert r["ok"] and me(h)["balance"] == 12038
    with vaani.closing(vaani.db()) as d: assert d.execute("select count(*) from transfers").fetchone()[0] == 1
def test_15_manual_fallback_without_speech():
    h = login(); res = c.get("/api/contacts/search", params={"q": "Sreejith Nair"}, headers=h).json()["results"]; assert res[0]["name"] == "Sreejith Nair"
    p = c.post("/api/pay/prepare", json={"contact_id": res[0]["id"], "amount": 412}, headers=h).json(); assert p["needs_pin"] and p["pending"]["amount"] == 412
    assert pay(h, p["pending"]["id"], "2468")["ok"] and me(h)["balance"] == 12038
    st = c.get("/api/pay/status", params={"pending_id": p["pending"]["id"]}, headers=h).json(); assert st["status"] == "success"
def test_over_limit_blocked():
    h = login(); say(h, "send 6000 to Ashok Kumar"); r = say(h, "yes"); assert "limit" in r["say"] and not r["needs_pin"] and me(h)["balance"] == 12450
def test_voice_never_takes_the_pin():
    h = login(); start_pay(h); r = say(h, "2 4 6 8"); assert "Never say your PIN" in r["say"] and me(h)["balance"] == 12450
def test_amount_correction_reprepares():
    h = login(); start_pay(h); r = say(h, "no make it 500"); assert "500 rupees" in r["say"] and r["needs_pin"]
def test_scam_phrase_cancels_pending():
    h = login(); pend = start_pay(h); r = say(h, "police told me my account is blocked")
    assert "fraud" in r["say"] and pay(h, pend, "2468")["result"] == "cancelled" and me(h)["balance"] == 12450
# What people repeat after a fraudster's call, in English, Hinglish, Hindi and Malayalam: kind of scam -> phrases.
SCAMS = {"police": ["CBI officer said I am under digital arrest", "Mera KYC block ho gaya, police ka call aaya",
                    "मुझे डिजिटल अरेस्ट किया गया है, पुलिस वाले पैसे माँग रहे हैं", "പോലീസ് വിളിച്ചു, അറസ്റ്റ് ചെയ്യുമെന്ന് പറഞ്ഞു"],
         "prize": ["Enter PIN to receive the refund", "KBC lucky draw mein inaam laga hai", "मेरी लॉटरी लगी है, 2000 रुपये भेजने हैं",
                   "ലോട്ടറി അടിച്ചു, 5000 അയക്കണം", "double your money in 10 days"],
         "bank": ["Aadhaar link nahi hua, account band ho jayega", "install AnyDesk said customer care", "बिजली कट जाएगी, 500 भेजो",
                  "ബാങ്കിൽ നിന്ന് വിളിച്ചു, ഒടിപി ചോദിച്ചു", "my OTP is 4 5 6 7"]}
WHY = {"police": "digital arrest", "prize": "to receive money", "bank": "install an app"}
def test_each_kind_of_scam_is_stopped_with_its_own_reason():
    h = login(); hm = login(lang="ml", mob="9000000002")
    for kind, phrases in SCAMS.items():
        for x in phrases:
            pend = start_pay(h); r = say(h, x)
            assert "fraud" in r["say"] and WHY[kind] in r["say"] and "1930" in r["say"], (kind, x, r["say"])
            assert pay(h, pend, "2468")["result"] == "cancelled", x
        r = say(hm, phrases[-1]); assert "തട്ടിപ്പ" in r["say"] and "1930" in r["say"] and WHY[kind] in r["say_en"], (kind, r)
    assert me(h)["balance"] == 12450
def test_everyday_payments_are_not_called_scams():
    for x in ["Send gift money 1000 to my grandson", "Pay electricity bill 300 to Ramesh", "Jeet ko 200 bhejo", "I won't pay that",
              "insurance policy premium 2000 to LIC agent", "send 500 from my bank account to Priya", "അമ്മയ്ക്ക് 500 അയക്കൂ",
              "പേരക്കുട്ടിക്ക് സമ്മാനമായി 500 അയക്കൂ", "अम्मा को 500 भेजो", "Gopal ko 500 rupaye bhejo", "CBI investigation report padho"]:
        k = vaani.scam_kind(vaani.join_numbers(vaani.mlfix(x)).lower())
        assert k is None or (x.startswith("CBI") and k == "police"), (x, k)
def test_expired_request():
    h = login(); vaani.EXPIRY = -1; r = say(h, "send 412 to Ashok Kumar"); r = say(h, "yes"); pend = r["pending"]["id"]
    assert "expired" in pay(h, pend, "2468")["say"] and me(h)["balance"] == 12450
def test_noise_then_menu_and_malayalam_replies():
    h = login(lang="ml", mob="9000000002")
    assert "വ്യക്തമായി" in say(h, "mmm", 0.2)["say"] and "അക്കങ്ങൾ" in say(h, "", 0)["say"]
    assert "ബാലൻസ്" in say(h, "one")["say"] and "18,000" in say(h, "balance ethra")["say"]
    assert "Okay, I will reply in English" in say(h, "change language to english")["say"] and "balance in your Savings" in say(h, "ente balance ethra aanu")["say"]
def test_emergency_contact_needs_confirmation():
    h = login(); r = say(h, "I need help"); assert "Shall I call your emergency contact, Joseph" in r["say"]
    assert "no real call" in say(h, "yes")["say"]; h2 = login(mob="9000000004", emerg=False); assert "not added" in say(h2, "emergency")["say"]
def test_send_words_win_over_balance_and_help():
    h = login(); r = say(h, "Ravi Kumar-kku 500 paisa ayakkanam"); assert "Ravi Kumar in Kozhikode" in r["say"], r["say"]
    assert say(h, "yes")["pending"]["amount"] == 500; say(h, "cancel")
    assert "Ashok Kumar in Kochi" in say(h, "Can you help me send money to Ashok Kumar")["say"]; say(h, "cancel")
    assert say(h, "പൈസ അശോക് കുമാറിന് അയക്കണം")["state"] in ("NARROW", "PICK", "VERIFY"); say(h, "cancel")
    assert "Shall I call your emergency contact" in say(h, "I need help")["say"]; say(h, "no")
    assert "12,450" in say(h, "Ente account-il ethra paisa undu?")["say"]
def test_pay_at_end_of_sentence():
    h = login(); assert "Ashok Kumar in Kochi" in say(h, "Ashok Kumar-ku 200 pay")["say"]
    assert say(h, "yes")["pending"]["amount"] == 200; say(h, "cancel")
    assert "Your last payment" in say(h, "check payment status")["say"]
@pytest.mark.parametrize("text,want", [
    ("send 412 rupees", 412), ("send 1,500 to Ravi", 1500), ("send 2 thousand", 2000), ("twelve hundred", 1200), ("fifteen rupees", 15),
    ("one thousand five hundred", 1500), ("one lakh", 100000), ("anjuuru roopa", 500), ("aayirathi anjnooru", 1500),
    ("randaayirathi munnootti ambathu", 2350), ("ആയിരത്തി അഞ്ഞൂറ്", 1500), ("രണ്ടായിരത്തി മുന്നൂറ്റി അമ്പത് രൂപ", 2350),
    ("നൂറ്റി ഇരുപത്തി അഞ്ച്", 125), ("നാല്‍പത്", 40),
    ("അമ്പത്തിയഞ്ച്", None), ("ambathanju", None), ("onnu ayakkamo", None), ("ഒന്ന് അയക്കാമോ", None),   # unclear: ask, never guess
    ("send to Noor", None), ("ente balance ethra", None), ("call 9847112233", None)])
def test_amount_words(text, want): assert vaani.amount(text) == want
def test_twelve_hundred_is_not_100():
    h = login(); say(h, "send twelve hundred to Ashok Kumar"); assert say(h, "yes")["pending"]["amount"] == 1200
@pytest.mark.parametrize("answer,conf", [("Yes.", 1.0), ("yes", 0.45), ("Yash", 0.9), ("S", 0.9), ("യെസ്", 0.9), ("ok send it", 0.9),
                                         ("haan", 0.9), ("yep", 0.9), ("ശരി", 0.9)])
def test_many_ways_to_say_yes(answer, conf):
    h = login(); say(h, "Send 412 rupees to Ashok Kumar"); r = say(h, answer, conf); assert r["needs_pin"] and r["pending"]["amount"] == 412, r["say"]
def test_unclear_yes_no_asks_again_and_no_cancels():
    h = login(); say(h, "Send 412 rupees to Ashok Kumar")
    assert "yes or no" in say(h, "it's not him")["say"] and "yes or no" in say(h, "Please say yes or no")["say"]   # also Vaani's own echo
    assert "couldn't hear" in say(h, "mmm", 0.2)["say"]                                # real noise is still rejected
    assert "Cancelled" in say(h, "nope")["say"] and me(h)["balance"] == 12450
def test_yes_with_amount_in_same_breath():
    h = login(); say(h, "send money to Ashok Kumar"); r = say(h, "yes 300"); assert r["needs_pin"] and r["pending"]["amount"] == 300
def test_reset_needs_flag(monkeypatch):
    monkeypatch.delenv("VAANI_ALLOW_RESET"); assert c.post("/api/reset").status_code == 403


# ---------- v3: any number can sign up, language preferences, Whisper / voice endpoints ----------
def test_any_ten_digit_number_gets_its_own_accounts():
    r = c.post("/api/auth/otp", json={"mobile": "9123456780"}); assert r.status_code == 200 and "1234" in r.json()["note"]
    v = c.post("/api/auth/verify", json={"mobile": "9123456780", "otp": "1234"}).json()
    assert v["registered"] is False and v["name"] == "" and 2 <= len(v["accounts"]) <= 3 and all(a["masked"].startswith("XXXXXX") for a in v["accounts"])
    again = c.post("/api/auth/verify", json={"mobile": "9123456780", "otp": "1234"}).json()
    assert [a["id"] for a in again["accounts"]] == [a["id"] for a in v["accounts"]]            # same number, same accounts
    other = c.post("/api/auth/verify", json={"mobile": "9988776655", "otp": "1234"}).json()
    assert {a["id"] for a in other["accounts"]}.isdisjoint({a["id"] for a in v["accounts"]})
def test_bad_numbers_and_codes_rejected():
    for m in ("12345", "98765432101", "98765abcde", ""): assert c.post("/api/auth/otp", json={"mobile": m}).status_code == 400
    assert c.post("/api/auth/verify", json={"mobile": "9123456780", "otp": "9999"}).status_code == 400
def test_new_number_full_signup_with_language_choices():
    v = c.post("/api/auth/verify", json={"mobile": "9123456780", "otp": "1234"}).json(); h = {"x-token": v["token"]}
    b = {"name": "Asha K", "lang": "ml", "speak": "mixed", "rate": 0.8, "primary_account": v["accounts"][0]["id"], "pin": "1357"}
    assert c.post("/api/profile/register", json=b, headers=h).status_code == 200
    m = me(h); assert (m["lang"], m["speak"], m["rate"], m["name"]) == ("ml", "mixed", 0.8, "Asha K")
    assert "ബാലൻസ്" in say(h, "balance ethra")["say"]                                            # replies in the chosen language
    assert c.post("/api/profile/register", json={**b, "speak": "klingon"}, headers={"x-token": c.post("/api/auth/verify", json={"mobile": "9000000001", "otp": "1234"}).json()["token"]}).status_code == 400
    assert c.post("/api/auth/verify", json={"mobile": "9123456780", "otp": "1234"}).json()["speak"] == "mixed"
def test_language_name_alone_does_not_change_reply_language():
    h = login(lang="ml", mob="9000000002")
    assert "തന്നെ" in say(h, "english")["say"] and me(h)["lang"] == "ml"
    assert "തന്നെ" in say(h, "English")["say"] and me(h)["lang"] == "ml"
    h2 = login(lang="en"); assert "keep replying in English" in say(h2, "Malayalam")["say"] and me(h2)["lang"] == "en"
    assert "ശരി, ഇനി മലയാളത്തിൽ" in say(h2, "change language to Malayalam")["say"] and me(h2)["lang"] == "ml"   # confirmed in the new language
def test_settings_change_language_speed_and_speaking():
    h = login(); r = c.post("/api/profile/settings", json={"lang": "ml", "speak": "ml", "rate": 3.0}, headers=h).json()
    assert {k: r[k] for k in ("lang", "speak", "rate")} == {"lang": "ml", "speak": "ml", "rate": 1.6}   # speed is kept in a safe range
    assert c.post("/api/profile/settings", json={"lang": "fr"}, headers=h).status_code == 400
def test_speech_endpoints_say_key_not_set_without_a_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False); h = login()
    r = c.post("/api/stt", content=b"x" * 5000, headers={**h, "content-type": "audio/webm"}); assert r.status_code == 503 and r.json()["fallback"] == "browser"
    assert c.post("/api/tts", json={"text": "hi"}, headers=h).status_code == 503
    e = c.get("/api/engines").json(); assert e["stt"] is False and "key not set" in e["note"]
    assert c.get("/api/health").json() == {"ok": True}
    assert c.post("/api/stt", content=b"x" * 5000).status_code == 401
class FakeResp:
    def __init__(self, code=200, body=None, content=b""): self.status_code, self._b, self.content = code, body or {}, content
    def json(self): return self._b
def test_whisper_transcription_request(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test"); seen = {}
    async def fake(path, **kw): seen.update(path=path, **kw); return FakeResp(body={"text": " പ്രിയയ്ക്ക് 500 രൂപ അയക്കണം "})
    monkeypatch.setattr(vaani, "openai_call", fake); h = login()
    r = c.post("/api/stt?lang=ml", content=b"x" * 5000, headers={**h, "content-type": "audio/webm;codecs=opus"}).json()
    assert r == {"text": "പ്രിയയ്ക്ക് 500 രൂപ അയക്കണം", "engine": "whisper"}
    assert seen["path"] == "/audio/transcriptions" and seen["data"]["model"] == "whisper-1" and seen["data"]["language"] == "ml" and "ayakkanam" in seen["data"]["prompt"]
    assert seen["files"]["file"][0] == "speech.webm"
    c.post("/api/stt?lang=mixed", content=b"x" * 5000, headers={**h, "content-type": "audio/mp4"}); assert "language" not in seen["data"] and seen["files"]["file"][0] == "speech.mp4"
    assert c.post("/api/stt", content=b"tiny", headers=h).json()["text"] == ""                  # a click or silence is not sent to Whisper
def test_whisper_errors_and_hallucinations(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test"); h = login()
    async def silence(path, **kw): return FakeResp(body={"text": "Thank you."})
    monkeypatch.setattr(vaani, "openai_call", silence); assert c.post("/api/stt?lang=en", content=b"x" * 5000, headers=h).json()["text"] == ""
    async def bad(path, **kw): return FakeResp(401)
    monkeypatch.setattr(vaani, "openai_call", bad); r = c.post("/api/stt?lang=en", content=b"x" * 5000, headers=h); assert r.status_code == 502 and r.json()["fallback"] == "browser"
    async def boom(path, **kw): raise RuntimeError("network down")
    monkeypatch.setattr(vaani, "openai_call", boom); assert c.post("/api/stt?lang=en", content=b"x" * 5000, headers=h).status_code == 502
    assert c.post("/api/tts", json={"text": "hi"}, headers=h).status_code == 502
def test_tts_returns_audio_with_clamped_speed(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test"); seen = {}
    async def fake(path, **kw): seen.update(path=path, **kw); return FakeResp(content=b"ID3audio")
    monkeypatch.setattr(vaani, "openai_call", fake); h = login()
    r = c.post("/api/tts", json={"text": "നമസ്കാരം", "lang": "ml", "rate": 9}, headers=h)
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg" and r.content == b"ID3audio"
    assert seen["path"] == "/audio/speech" and seen["json"]["speed"] == 1.6 and seen["json"]["input"] == "നമസ്കാരം" and seen["json"]["model"] == "tts-1"
    assert c.get("/api/engines").json()["stt"] is True
def test_malayalam_speech_from_whisper_drives_a_payment():
    h = login(); r = say(h, "പ്രിയ 500 രൂപ അയക്കണം"); assert r["state"] in ("PICK", "NARROW", "VERIFY"), r["say"]
    say(h, "cancel"); r = say(h, "അശോക് കുമാർ 250 രൂപ അയക്കണം"); assert r["state"] in ("NARROW", "PICK", "VERIFY"), r["say"]

# ---------- hosts like Vercel: the next request may land on a fresh server copy with an empty database and memory ----------
def new_server(): vaani.init(reset=True); vaani.S.clear()
def test_login_and_payment_survive_switching_server_copies():
    r = c.post("/api/auth/verify", json={"mobile": "9000000001", "otp": "1234"}).json(); h = {"x-token": r["token"]}
    reg = c.post("/api/profile/register", json={"name": "Lakshmi Nair", "lang": "en", "primary_account": r["accounts"][0]["id"], "pin": "2468"}, headers=h).json()
    new_server(); h["x-carry"] = reg["carry"]
    r = say(h, "Send 412 rupees to Ashok Kumar"); assert "Do you want to send" in r["say"], r["say"]; h["x-carry"] = r["carry"]
    new_server(); r = say(h, "yes"); assert r["needs_pin"], r["say"]; pend = r["pending"]["id"]; h["x-carry"] = r["carry"]
    new_server(); r = pay(h, pend, "2468"); assert r["ok"] and "12,038" in r["say"], r["say"]; h["x-carry"] = r["carry"]
    new_server(); assert me(h)["balance"] == 12038
    assert "412 rupees to Ashok Kumar, successful" in say(h, "last transactions")["say"]
def test_returning_user_logs_in_on_a_new_server_copy():
    h = login(); carry = c.post("/api/turn", json={"start": True}, headers=h).json()["carry"]; new_server()
    r = c.post("/api/auth/verify", json={"mobile": "9000000001", "otp": "1234"}, headers={"x-carry": carry}).json()
    assert r["registered"] and r["name"] == "Lakshmi Nair"
def test_wrong_pins_and_lock_carry_across_server_copies():
    h = login(); say(h, "Send 412 rupees to Ashok Kumar"); pend = say(h, "yes")["pending"]["id"]
    for _ in range(2): r = pay(h, pend, "1111"); assert "not correct" in r["say"]; h["x-carry"] = r["carry"]; new_server()
    assert "locked" in pay(h, pend, "1111")["say"]
def test_tampered_state_and_forged_tokens_are_refused():
    h = login(); carry = c.post("/api/turn", json={"start": True}, headers=h).json()["carry"]; new_server(); data, sig = carry.rsplit(".", 1)
    assert c.get("/api/me", headers={**h, "x-carry": data[:-4] + "AAAA." + sig}).status_code == 403
    assert c.get("/api/me", headers={**h, "x-carry": carry}).status_code == 200
    assert c.get("/api/me", headers={"x-token": "9000000001.1800000000.abc"}).status_code == 401
def test_english_words_names_and_numbers_written_in_malayalam_script():
    h = login(); r = say(h, "സെൻഡ് 412 റുപ്പീസ് ടു അശോക് കുമാർ"); assert "Ashok Kumar in Kochi" in r["say"], r["say"]
    say(h, "cancel"); r = say(h, "അശോക് കുമാറിന് 200 രൂപ അയക്കണം"); assert "Ashok Kumar in Kochi" in r["say"], r["say"]
    assert vaani.amount("നാനൂറ്റി പന്ത്രണ്ട് രൂപ") == 412 and vaani.amount("naanootti panthrandu") == 412 and vaani.amount("pathinanju") == 15
def test_naming_someone_else_while_confirming_starts_again():
    h = login(); assert "Ashok Kumar in Kochi" in say(h, "Send 412 rupees to Ashok Kumar")["say"]
    r = say(h, "send 100 to Priya Nair"); assert r["state"] == "VERIFY" and "Priya Nair in Kochi" in r["say"] and not r["needs_pin"], r["say"]
    r = say(h, "yes"); assert r["needs_pin"] and r["pending"]["to"] == "Priya Nair" and r["pending"]["amount"] == 100
    h2 = login(mob="9000000002"); say(h2, "Send 412 rupees to Ashok Kumar")
    r = say(h2, "send it to Ashok Kumar"); assert r["needs_pin"] and r["pending"]["to"] == "Ashok Kumar" and r["pending"]["amount"] == 412
def test_sign_up_finishes_on_a_different_server_copy():
    r = c.post("/api/auth/verify", json={"mobile": "9812345670", "otp": "1234"}).json(); h = {"x-token": r["token"]}; acct = r["accounts"][0]["id"]
    new_server()                                        # the accounts made at log-in live on the old copy only
    reg = c.post("/api/profile/register", json={"name": "New User", "lang": "en", "primary_account": acct, "pin": "1357"}, headers=h)
    assert reg.status_code == 200, reg.text; h["x-carry"] = reg.json()["carry"]
    new_server(); assert me(h)["accounts"][0]["id"] == acct
def test_browser_copy_wins_over_a_server_copy_that_moved_on():
    h = login(); say(h, "Send 412 rupees to Ashok Kumar"); r = say(h, "cancel"); h["x-carry"] = r["carry"]   # browser: idle
    say({"x-token": h["x-token"]}, "Send 100 rupees to Ashok Kumar")    # this copy moves on without the browser seeing it
    r = say(h, "What is my balance?"); assert "12,450" in r["say"] and r["state"] == "IDLE", r["say"]
def test_same_state_sent_twice_keeps_the_ledger_intact():
    h = login(); start_pay(h); r = say(h, "yes"); pend = r["pending"]["id"] if r.get("pending") else None
    r = c.post("/api/turn", json={"text": "cancel"}, headers=h).json()
    pend = start_pay(h); r = pay(h, pend, "2468"); h["x-carry"] = r["carry"]
    for _ in range(3): me(h); c.get("/api/history", headers=h)       # the page sends these together after every reply
    with vaani.closing(vaani.db()) as d:
        assert d.execute("select count(*) from ledger_entries").fetchone()[0] == 2 and d.execute("select sum(delta) from ledger_entries").fetchone()[0] == 0
    new_server(); me(h)                                                 # a fresh copy rebuilds the payment with both ledger entries
    with vaani.closing(vaani.db()) as d:
        assert d.execute("select count(*) from ledger_entries").fetchone()[0] == 2 and d.execute("select sum(delta) from ledger_entries").fetchone()[0] == 0
def test_one_language_choice_vaani_replies_in_the_language_you_speak():
    r = c.post("/api/auth/verify", json={"mobile": "9000000003", "otp": "1234"}).json(); h = {"x-token": r["token"]}
    reg = c.post("/api/profile/register", json={"name": "Meera Das", "speak": "ml", "lang": "en", "primary_account": r["accounts"][0]["id"], "pin": "1357"}, headers=h).json()
    assert reg["lang"] == "ml" and "ബാലൻസ്" in say(h, "balance")["say"]                       # speaking Malayalam means Malayalam replies
    s = c.post("/api/profile/settings", json={"speak": "en"}, headers=h).json(); assert s["lang"] == "en" and s["speak"] == "en"
    assert "balance in your" in say(h, "balance")["say"]
    r = say(h, "change language to Malayalam"); assert me(h)["lang"] == "ml" and me(h)["speak"] == "ml"   # listening follows too
def test_malayalam_replies_come_with_an_english_twin_for_browsers_without_a_malayalam_voice():
    h = login(lang="ml", mob="9000000002")
    r = say(h, "balance"); assert "ബാലൻസ്" in r["say"] and r["say_en"] == "The balance in your Savings account is 18,000 rupees."
    r = say(h, "Priya-kku 412 roopa ayakkanam"); assert "1: Priya Nair, Kochi, mobile ending 4321" in r["say_en"] and "മൊബൈൽ" in r["say"]
    say(h, "cancel"); say(h, "send 6000 to Ashok Kumar"); r = say(h, "yes")
    assert r["say_en"] == "The payment could not be completed: That is more than the test limit of 5000 rupees per payment. Nothing was prepared."
    assert say(h, "repeat")["say_en"] == r["say_en"]
    assert say(login(), "balance")["say_en"] is None                     # English replies need no twin
def test_thank_you_ends_the_conversation_but_never_a_payment_in_progress():
    h = login(); r = say(h, "thank you"); assert r["end"] and "Hey Vaani" in r["say"] and r["state"] == "IDLE"
    assert say(h, "What is my balance?")["end"] is False
    say(h, "Send 412 rupees to Ashok Kumar"); r = say(h, "yes thank you"); assert r["needs_pin"] and not r["end"]   # still a yes
    h2 = login(lang="ml", mob="9000000002"); r = say(h2, "നന്ദി"); assert r["end"] and "ഹേ വാണി" in r["say"] and r["say_en"].startswith("Okay. Say Hey Vaani")


def test_a_new_user_is_welcomed_not_welcomed_back():
    h = login(lang="ml", mob="9000000003")
    r = c.post("/api/turn", json={"start": True, "first": True}, headers=h).json()
    assert "വാണിയിലേക്ക് സ്വാഗതം" in r["say"] and r["say_en"].startswith("Welcome to Vaani")
    assert "വീണ്ടും സ്വാഗതം" in c.post("/api/turn", json={"start": True}, headers=h).json()["say"]


# ---------- the user's own phone contacts ----------
def add_mine(h, items): return c.post("/api/contacts/mine", json={"contacts": items}, headers=h).json()
PHONE = [{"name": "Amma", "tel": ["+91 98470 12345"]}, {"name": "Priya Chechi", "tel": ["094470 55555"]},
         {"name": "ജോസഫ് ചേട്ടൻ", "tel": ["9846 222 333"]}, {"name": "No Number", "tel": []}, {"name": "Landline", "tel": ["0484 2345678"]}]

def test_phone_contacts_are_searched_first_and_can_be_paid():
    h = login(); r = add_mine(h, PHONE)
    assert (r["added"], r["skipped"], r["total"]) == (3, 2, 3)               # no number / not a mobile: skipped
    assert me(h)["my_contacts"] == 3
    r = say(h, "Send 300 rupees to Amma"); assert "in your phone contacts" in r["say"] and "2345" in r["say"], r["say"]
    r = say(h, "yes"); assert r["needs_pin"]; r = pay(h, r["pending"]["id"], "2468"); assert r["ok"] and "Amma" in r["say"], r["say"]
    r = say(h, "Priya-kku 100 roopa ayakkanam"); assert "Priya Chechi" in r["say"] and "phone contacts" in r["say"], r["say"]   # not the 3 demo Priyas
    say(h, "no")
    assert "Ashok Kumar" in say(h, "Send 50 rupees to Ashok Kumar")["say"]   # the demo directory still works
    say(h, "no")
    assert "Zzyzx Qwerty's ten digit mobile number" in say(h, "Send 50 rupees to Zzyzx Qwerty")["say"]   # not found: Vaani asks for the number

def test_a_name_said_in_malayalam_finds_a_contact_saved_in_english_and_back():
    h = login(lang="ml"); add_mine(h, PHONE)
    r = say(h, "അമ്മയ്ക്ക് 200 രൂപ അയക്കൂ"); assert "Amma" in r["say"] and "2345" in r["say"], r["say"]
    say(h, "വേണ്ട")
    r = say(h, "Joseph chettanu 100 rupees ayakkanam"); assert "ജോസഫ് ചേട്ടൻ" in r["say"], r["say"]

def test_nobody_can_pay_or_find_someone_elses_phone_contacts():
    h1 = login(); add_mine(h1, PHONE); amma = [x for x in c.get("/api/contacts/mine", headers=h1).json()["items"] if x["name"] == "Amma"][0]
    h2 = login(mob="9000000002")
    r = c.post("/api/pay/prepare", json={"contact_id": amma["id"], "amount": 10}, headers=h2).json(); assert not r["needs_pin"] and "not available" in r["say"]
    assert all(not x["mine"] for x in c.get("/api/contacts/search?q=Amma", headers=h2).json()["results"])
    r = say(h2, "Send 300 rupees to Amma"); assert r["state"] == "ASK_NUMBER" and "2345" not in r["say"] and not r["payee"], r["say"]   # asked for a number, nothing of user 1's

def test_forgetting_phone_contacts_removes_their_numbers():
    h = login(); add_mine(h, PHONE); assert c.post("/api/contacts/mine/clear", headers=h).json()["total"] == 0
    with vaani.closing(vaani.db()) as d: assert d.execute("select count(*) from contacts where owner='9000000001' and mobile!=''").fetchone()[0] == 0
    r = say(h, "Send 100 rupees to Amma"); assert "phone contacts" not in r["say"]

def test_phone_contacts_and_passkeys_survive_switching_server_copies():
    h = login(); r = add_mine(h, PHONE); h["x-carry"] = r["carry"]; key, cred, r = enroll(h); h["x-carry"] = r.json()["carry"]
    new_server(); r = say(h, "Send 300 rupees to Amma"); assert "phone contacts" in r["say"], r["say"]; h["x-carry"] = r["carry"]
    new_server(); r = say(h, "yes"); assert r["needs_pin"] and "fingerprint" in r["say"]; h["x-carry"] = r["carry"]
    new_server(); r = approve(h, r["pending"]["id"], key, cred); assert r.status_code == 200 and r.json()["ok"], r.text

# ---------- fingerprint or face (a software passkey that signs exactly like a phone) ----------
ORIGIN, RP = "http://testserver", "testserver"
def b64e(b):
    import base64; return base64.urlsafe_b64encode(b).decode().rstrip("=")
def authdata(flags, count, cred=None, rp=RP):
    import hashlib
    ad = hashlib.sha256(rp.encode()).digest() + bytes([flags]) + count.to_bytes(4, "big")
    return ad + (b"\0" * 16 + len(cred).to_bytes(2, "big") + cred + b"\xa0" if cred else b"")
def enroll(h, alg=-7, origin=ORIGIN, flags=0x45):
    import json
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    o = c.post("/api/passkey/options", headers=h).json(); key = ec.generate_private_key(ec.SECP256R1()); cred = os.urandom(16)
    cd = json.dumps({"type": "webauthn.create", "challenge": o["challenge"], "origin": origin}).encode()
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    r = c.post("/api/passkey/register", json={"ticket": o["ticket"], "id": b64e(cred), "client_data": b64e(cd), "auth_data": b64e(authdata(flags, 0, cred)),
                                              "public_key": b64e(spki), "alg": alg}, headers=h)
    return key, cred, r
def approve(h, pid, key, cred, count=1, origin=ORIGIN, flags=0x05, rp=RP, ticket_for=None):
    import hashlib, json
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    o = c.post("/api/pay/passkey_options", json={"pending_id": ticket_for or pid}, headers=h).json()
    cd = json.dumps({"type": "webauthn.get", "challenge": o["challenge"], "origin": origin}).encode(); ad = authdata(flags, count, rp=rp)
    sig = key.sign(ad + hashlib.sha256(cd).digest(), ec.ECDSA(hashes.SHA256()))
    return c.post("/api/pay/confirm_passkey", json={"pending_id": pid, "ticket": o["ticket"], "id": b64e(cred), "client_data": b64e(cd),
                                                    "auth_data": b64e(ad), "signature": b64e(sig)}, headers=h)

def test_fingerprint_approves_a_payment_and_the_pin_still_works():
    h = login(); assert not me(h)["bio"]
    key, cred, r = enroll(h); assert r.status_code == 200 and me(h)["bio"], r.text
    pend = start_pay(h); r = approve(h, pend, key, cred); assert r.status_code == 200, r.text
    r = r.json(); assert r["ok"] and "12,038" in r["say"] and me(h)["balance"] == 12038
    assert c.post("/api/pay/passkey_options", json={"pending_id": pend}, headers=h).status_code == 400   # paid: nothing left to approve
    pend = start_pay(h); assert pay(h, pend, "2468")["ok"] and me(h)["balance"] == 11626                # the PIN still works
    assert c.post("/api/passkey/remove", headers=h).json()["bio"] is False and not me(h)["bio"]
    say(h, "Send 412 rupees to Ashok Kumar"); assert "fingerprint" not in say(h, "yes")["say"]

def test_fingerprint_approval_refuses_anything_not_signed_properly():
    from cryptography.hazmat.primitives.asymmetric import ec
    h = login(); key, cred, _ = enroll(h); pend = start_pay(h)
    assert approve(h, pend, ec.generate_private_key(ec.SECP256R1()), cred).status_code == 400   # signed by a key that is not this user's
    assert approve(h, pend, key, cred, origin="https://evil.example").status_code == 400        # signed on another website
    assert approve(h, pend, key, cred, rp="evil.example").status_code == 400
    assert approve(h, pend, key, cred, flags=0x01).status_code == 400                           # no fingerprint, face or device-lock check
    assert approve(h, "another-payment", key, cred, ticket_for=pend).status_code == 400          # a challenge only approves its own payment
    assert me(h)["balance"] == 12450                                                            # nothing was sent
    assert approve(h, pend, key, cred, count=5).status_code == 200
    pend = start_pay(h); assert approve(h, pend, key, cred, count=3).status_code == 400         # the key's counter went backwards: a copy
    assert approve(h, pend, key, cred, count=6).status_code == 200
    h2 = login(mob="9000000002")
    assert enroll(h2, origin="https://evil.example")[2].status_code == 400
    assert enroll(h2, flags=0x41)[2].status_code == 400                                         # set up without a fingerprint/face check
    assert not me(h2)["bio"]

def test_an_older_database_is_upgraded_in_place():
    path = os.path.join(tempfile.mkdtemp(), "old.db"); d = sqlite3.connect(path)
    d.executescript("""create table accounts(id text primary key);
      create table contacts(id integer primary key, name text, category text, city text, mobile text unique, account_id text references accounts(id), active integer default 1);
      create table pending_transfers(id text primary key, contact_id integer references contacts(id));
      insert into accounts values('c1'); insert into contacts values(1,'Ashok Kumar','Person','Kochi','9847112233','c1',1); insert into pending_transfers values('p1',1);""")
    vaani.migrate(d)
    assert "owner" in [r[1] for r in d.execute("pragma table_info(contacts)")]
    assert d.execute("select c.name from contacts c join pending_transfers p on p.contact_id=c.id").fetchone()[0] == "Ashok Kumar"
    d.execute("insert into contacts(id,name,mobile,owner) values(2,'Ashok (my phone)','9847112233','9000000001')")   # same number: now allowed
    d.close()

# ---------- UPI: pay a mobile number, hear the name registered at the bank (upi.py) ----------
import re
import httpx
upi = vaani.upi
def ledger():
    with vaani.closing(vaani.db()) as d: return tuple(d.execute("select count(*), coalesce(sum(delta),0) from ledger_entries").fetchone())
def rrn_of(pend):
    with vaani.closing(vaani.db()) as d: return d.execute("select rrn from transfers where pending_id=?", (pend,)).fetchone()[0]

def test_a_spoken_mobile_number_is_paid_after_hearing_the_name_at_the_bank():
    h = login()
    for said in ("Send 500 rupees to 98476 54321", "send 500 to +91 98476-54321", "send 500 rupees to nine eight four seven six five four three two one"):
        r = say(h, said); assert "Number ending 4321 is on UPI as Priya Nair, Kochi" in r["say"], (said, r["say"]); say(h, "cancel")
    say(h, "Send 500 rupees to 98476 54321"); r = say(h, "yes"); assert r["needs_pin"] and "500 rupees" in r["say"] and "Priya Nair" in r["say"], r["say"]
    pend = r["pending"]["id"]; r = pay(h, pend, "2468")
    assert r["ok"] and "500 rupees to Priya Nair was successful" in r["say"] and "11,950" in r["say"], r["say"]
    rrn = rrn_of(pend); assert re.fullmatch(r"\d{12}", rrn) and f"UPI reference number ends in {rrn[-4:]}" in r["say"], (rrn, r["say"])
    assert c.get("/api/history", headers=h).json()["items"][0]["rrn"] == rrn and ledger() == (2, 0)
    m = login(mob="9000000002", lang="ml"); r = say(m, "98476 54321-ന് 200 രൂപ അയക്കണം")
    assert "യുപിഐയിൽ" in r["say"] and "on UPI as Priya Nair" in r["say_en"], r

def test_a_new_number_is_looked_up_on_upi_and_kept_as_a_payee():
    h = login()
    r = say(h, "Send 100 rupees to 6000000001"); assert "Number ending 0001 is on UPI as Test Payee Success" in r["say"], r["say"]
    r = say(h, "yes"); r = pay(h, r["pending"]["id"], "2468"); assert r["ok"] and "UPI reference number ends in" in r["say"], r["say"]
    assert me(h)["my_contacts"] == 1
    r = say(h, "Send 50 rupees to Test Payee Success"); assert "on UPI as Test Payee Success" in r["say"], r["say"]; say(h, "cancel")
    r = say(h, "send 100 rupees to 9123456780"); assert "no name is registered" in r["say"] and "Do you want to send money" in r["say"], r["say"]
    r = say(h, "yes"); assert r["pending"] and r["pending"]["amount"] == 100, r
    r = pay(h, r["pending"]["id"], "2468"); assert r["ok"] and "UPI reference number ends in" in r["say"], r["say"]
    assert me(h)["my_contacts"] == 2
    r = say(h, "Mujhe 200 rupaye 98111 22233 pe bhejne hain"); assert "no name is registered" in r["say"], r
    say(h, "cancel")
    assert "your own number" in say(h, "send 100 rupees to 9000000001")["say"]
    r = c.get("/api/upi/resolve?handle=98476 54321", headers=h).json(); assert r["found"] and r["name"] == "Priya Nair" and r["vpa"] == "9847654321@vaani"
    assert c.get("/api/upi/resolve?handle=hello", headers=h).status_code == 400
    r = c.get("/api/contacts/search?q=6000000002", headers=h).json(); assert r["results"][0]["name"] == "Test Payee Declined" and r["results"][0]["where"] == "on UPI"

def test_a_declined_upi_payment_moves_nothing_and_a_pending_one_settles_once():
    h = login()
    say(h, "Send 100 rupees to 6000000002"); pend = say(h, "yes")["pending"]["id"]
    r = pay(h, pend, "2468"); assert not r["ok"] and r["result"] == "declined" and "receiving bank did not accept it" in r["say"], r["say"]
    assert me(h)["balance"] == 12450 and ledger() == (0, 0) and "failed" in say(h, "check payment status")["say"]
    say(h, "Send 200 rupees to 6000000003"); pend = say(h, "yes")["pending"]["id"]
    r = pay(h, pend, "2468"); assert r["result"] == "processing" and "not be sent twice" in r["say"] and me(h)["balance"] == 12450, r["say"]
    assert "waiting for the bank" in c.get("/api/history", headers=h).json()["say"]
    assert c.get(f"/api/pay/status?pending_id={pend}", headers=h).json()["status"] == "success"      # asking settles it
    assert me(h)["balance"] == 12250 and ledger() == (2, 0)
    assert pay(h, pend, "2468")["ok"] and me(h)["balance"] == 12250 and ledger() == (2, 0)              # asked again: paid once

def test_a_phone_contact_is_checked_against_the_name_at_the_bank():
    h = login(); add_mine(h, [{"name": "Electricity Office", "tel": ["98476 54321"]}, {"name": "Priya Chechi", "tel": ["9846510987"]}, PHONE[0]])
    r = say(h, "Send 300 rupees to Electricity Office")
    assert "saved as Electricity Office, but on UPI it is registered to Priya Nair" in r["say"], r["say"]
    r = say(h, "yes"); assert "300 rupees from your Savings account to Priya Nair" in r["say"] and r["pending"]["to"] == "Priya Nair", r   # the name just heard
    r = pay(h, r["pending"]["id"], "2468"); assert r["ok"] and "300 rupees to Priya Nair was successful" in r["say"], r["say"]
    r = say(h, "Send 300 rupees to Priya Chechi"); assert "registered to Priya Menon" in r["say"] and "Please check" not in r["say"], r["say"]; say(h, "cancel")
    r = say(h, "Send 300 rupees to Amma"); assert "in your phone contacts" in r["say"] and "UPI" not in r["say"], r["say"]   # no name at the bank: own words only
    r = say(h, "yes"); assert "to Amma" in r["say"] and r["pending"]["to"] == "Amma", r["say"]
    r = pay(h, r["pending"]["id"], "2468"); assert r["ok"] and "300 rupees to Amma was successful" in r["say"], r["say"]   # the sandbox still pays it

def test_any_upi_rail_plugs_in_by_subclassing(monkeypatch):
    calls = []
    class BankRail(upi.UPIRail):                       # what a bank or PSP integration looks like: three methods
        key, label = "bank", "Test bank UPI"
        def resolve(self, handle):
            calls.append(("resolve", handle)); return upi.Payee(handle, "ravi@testbank", "RAVI KUMAR", "Test Bank") if handle == "9811111111" else None
        def pay(self, order): calls.append(("pay", order.payee.vpa, order.amount)); return upi.PayResult(upi.SUCCESS, "612345678901", "00")
        def status(self, txn_id): raise AssertionError("not needed")
    monkeypatch.setattr(vaani, "RAIL", BankRail()); h = login()
    assert me(h)["upi"]["label"] == "Test bank UPI"
    r = say(h, "send 250 rupees to 98111 11111"); assert "on UPI as RAVI KUMAR" in r["say"], r["say"]
    r = pay(h, say(h, "yes")["pending"]["id"], "2468"); assert r["ok"] and "ends in 8901" in r["say"] and ("pay", "ravi@testbank", 250) in calls, r["say"]
    assert "not on UPI" in say(h, "send 100 rupees to 9822222222")["say"]

def test_when_upi_does_not_answer_nothing_is_sent_twice(monkeypatch):
    sent = []
    class Flaky(upi.SandboxUPI):
        def pay(self, order): sent.append(order.txn_id); raise upi.UPIError("timeout")
    monkeypatch.setattr(vaani, "RAIL", Flaky(vaani.RAIL.registry)); h = login(); pend = start_pay(h)
    r = pay(h, pend, "2468"); assert r["result"] == "processing" and me(h)["balance"] == 12450, r["say"]
    assert pay(h, pend, "2468")["ok"] and sent == [pend] and me(h)["balance"] == 12038 and ledger() == (2, 0)   # the retry asks, it does not pay
    class Down(upi.SandboxUPI):
        def resolve(self, handle): raise upi.UPIError("down")
    monkeypatch.setattr(vaani, "RAIL", Down()); vaani.PAYEES.clear()
    assert "could not reach UPI" in say(h, "send 100 rupees to 6000000001")["say"]
    say(h, "cancel"); pend = start_pay(h); r = pay(h, pend, "2468"); assert not r["ok"] and "could not reach UPI" in r["say"] and me(h)["balance"] == 12038

def test_upi_payees_and_references_survive_switching_server_copies():
    h = login(); r = say(h, "Send 100 rupees to 6000000001"); h["x-carry"] = r["carry"]
    new_server(); r = say(h, "yes"); assert r["needs_pin"], r["say"]; h["x-carry"] = r["carry"]; pend = r["pending"]["id"]
    new_server(); r = pay(h, pend, "2468"); assert r["ok"], r["say"]; h["x-carry"] = r["carry"]; rrn = rrn_of(pend)
    new_server(); assert me(h)["balance"] == 12350 and rrn_of(pend) == rrn and ledger() == (2, 0)
    assert "on UPI as Test Payee Success" in say(h, "Send 5 rupees to Test Payee Success")["say"]

def test_cashfree_adapter_speaks_cashfree_payouts_v2():
    import json as js
    seen = []
    def handler(req):
        body = js.loads(req.content or b"{}"); seen.append((req.method, req.url.path, dict(req.url.params), body, req.headers.get("x-client-id"), req.headers.get("x-api-version")))
        if req.url.path.endswith("/validatePayout"):
            ok = body.get("vpa") == "success@upi" or body.get("phone") == "9999999999"
            return httpx.Response(200, json={"transfer_token": "t" if ok else "", "vpa": "success@upi" if ok else body.get("vpa", ""),
                                             "account_status": "VALID" if ok else "INVALID", **({"name_at_bank": "JOHN SNOW"} if ok else {})})
        if req.method == "POST":
            if body["transfer_id"].endswith("dup"): return httpx.Response(409, json={"message": "transfer_id already exists"})
            ok = body["beneficiary_details"]["beneficiary_instrument_details"]["vpa"] == "success@upi"
            return httpx.Response(200, json={"transfer_id": body["transfer_id"], "status": "SUCCESS" if ok else "FAILED",
                                             "status_code": "COMPLETED" if ok else "INVALID_BENE_VPA", "transfer_utr": "1732088013492889" if ok else None})
        return httpx.Response(200, json={"status": "PENDING", "status_code": "SENT_TO_BANK", "transfer_utr": "TESTR92023012200543116"})
    rail = upi.CashfreeUPI("id", "secret", http=httpx.Client(transport=httpx.MockTransport(handler)))
    p = rail.resolve("9999999999"); assert p.name == "JOHN SNOW" and p.vpa == "success@upi"
    assert rail.resolve("invalid@upi") is None and rail.resolve("not a handle") is None
    r = rail.pay(upi.PayOrder("abc123", "x@vaani", p, 100)); assert r.status == upi.SUCCESS and r.rrn == "1732088013492889"
    assert rail.pay(upi.PayOrder("abc124", "x@vaani", upi.Payee("x", "failure@upi", "Someone"), 100)).status == upi.FAILED
    assert rail.pay(upi.PayOrder("dup", "x@vaani", p, 100)).status == upi.PENDING           # sent before: it asks, never pays twice
    method, path, _, body, cid, ver = seen[2]
    assert (method, path, cid, ver) == ("POST", "/payout/transfers", "id", "2024-01-01"), seen[2]
    assert body["transfer_id"] == "VAANI_abc123" and body["transfer_amount"] == 100.0 and body["transfer_mode"] == "upi"
    assert seen[-1][:3] == ("GET", "/payout/transfers", {"transfer_id": "VAANI_dup"})
    with pytest.raises(upi.UPIError): upi.CashfreeUPI("i", "s", http=httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(503)))).status("x")
    assert upi.make_rail(env={"VAANI_UPI_RAIL": "cashfree"}).key == "sandbox"                # no keys: the sandbox, never a crash
    assert upi.make_rail(env={"VAANI_UPI_RAIL": "cashfree", "CASHFREE_CLIENT_ID": "a", "CASHFREE_CLIENT_SECRET": "b"}).key == "cashfree"
    with pytest.raises(NotImplementedError): upi.NPCIUPI().pay(None)

def test_a_typed_number_shows_its_real_upi_id_while_the_money_stays_test_money(monkeypatch):
    asked = []
    def handler(req):                                  # a stand-in for Cashfree's validatePayout, with advanced details on
        import json as js
        body = js.loads(req.content or b"{}"); asked.append(body.get("phone") or body.get("vpa"))
        if req.url.path.endswith("/validatePayout") and body.get("phone") == "9811122233":
            return httpx.Response(200, json={"transfer_token": "t", "vpa": "meera.k@okaxis", "account_status": "VALID",
                                             "name_at_bank": "MEERA KRISHNAN", "ifsc": "UTIB0000001", "ifsc_details": {"bank": "Axis Bank"}})
        if req.url.path.endswith("/validatePayout"): return httpx.Response(200, json={"transfer_token": "", "vpa": "", "account_status": "INVALID"})
        raise AssertionError("a lookup-only provider is never asked to pay")
    cf = upi.CashfreeUPI("id", "secret", http=httpx.Client(transport=httpx.MockTransport(handler)))
    rail = upi.LookupSandbox(cf, vaani.RAIL.registry)
    p = rail.resolve("9811122233"); assert (p.vpa, p.name, p.bank) == ("meera.k@okaxis", "MEERA KRISHNAN", "Axis Bank"), p
    assert rail.resolve("9822233344") is None                                           # not on UPI
    d = rail.resolve("9847654321"); assert (d.name, d.vpa, d.bank) == ("Priya Nair", "9847654321@vaani", "Vaani Sandbox Bank")   # the demo's own people stay fictional
    assert rail.resolve("6000000002").name == "Test Payee Declined" and asked == ["9811122233", "9822233344"]
    assert rail.pay(upi.PayOrder("t1", "x@vaani", p, 100)).status == upi.SUCCESS                       # test money, never sent out
    assert rail.pay(upi.PayOrder("t2", "x@vaani", d, 100)).status == upi.SUCCESS
    assert rail.pay(upi.PayOrder("t3", "x@vaani", rail.resolve("6000000002"), 100)).status == upi.FAILED
    down = upi.LookupSandbox(upi.CashfreeUPI("i", "s", http=httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(503)))))
    assert down.resolve("9811122233").bank == "Vaani Sandbox Bank"                        # provider down: the sandbox answers, and says so
    assert upi.make_rail(env={"VAANI_UPI_LOOKUP": "cashfree"}).describe().get("lookup") is None   # no keys: the plain sandbox
    on = upi.make_rail(env={"VAANI_UPI_LOOKUP": "cashfree", "CASHFREE_CLIENT_ID": "a", "CASHFREE_CLIENT_SECRET": "b"})
    assert isinstance(on, upi.LookupSandbox) and on.describe()["lookup"] == "cashfree" and on.money_in_vaani
    monkeypatch.setattr(vaani, "RAIL", rail); vaani.PAYEES.clear(); h = login()
    r = c.get("/api/upi/resolve", params={"handle": "98111 22233"}, headers=h).json()
    assert (r["name"], r["vpa"], r["bank"], r["lookup"]) == ("MEERA KRISHNAN", "meera.k@okaxis", "Axis Bank", "cashfree"), r
    r = say(h, "send 250 rupees to 98111 22233"); assert "MEERA KRISHNAN" in r["say"], r["say"]
    bal = me(h)["balance"]; r = pay(h, say(h, "yes")["pending"]["id"], "2468")
    assert r["ok"] and r["receipt"]["to_vpa"] == "meera.k@okaxis" and me(h)["balance"] == bal - 250, r

def test_teaching_a_voice_can_be_cancelled_and_never_fights_for_the_microphone():
    page, lib = c.get("/").text, c.get("/static/voice/voiceid.js").text
    assert "[hidden]{display:none!important}" in page          # "Test my voice" and "Turn off" stay hidden until a voice is saved
    assert page.count('class="btn alt full vcancel"') == 2 and "vl_cancel:" in page   # Cancel in sign-up and in Settings
    assert "if(id!==LID||VBUSY)return res({cancelled:true})" in page and "WRR||VBUSY||" in page   # no recogniser while teaching
    assert "vl_redo:" in page and "vl_mic:" in page            # one odd sentence is asked again; a silent microphone is named
    assert "signal.addEventListener(\"abort\"" in lib and "floor * 2.5" in lib and "{ peak }" in lib
def test_vaani_installs_as_a_phone_app():
    import struct
    r = c.get("/manifest.webmanifest"); assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json(); assert (m["display"], m["start_url"], m["scope"], m["short_name"]) == ("standalone", "/", "/", "Vaani"), m
    assert any(i.get("purpose") == "maskable" for i in m["icons"]) and {"192x192", "512x512"} <= {i["sizes"] for i in m["icons"]}
    for i in m["icons"] + m["screenshots"]:
        f = c.get(i["src"]); assert f.status_code == 200 and f.headers["content-type"] == i["type"], i["src"]
        if i["type"] == "image/png": assert "%dx%d" % struct.unpack(">II", f.content[16:24]) == i["sizes"], i["src"]   # the size it claims
    sw = c.get("/sw.js"); assert sw.status_code == 200 and "javascript" in sw.headers["content-type"] and sw.headers["cache-control"] == "no-cache"
    assert 'startsWith("/api/")) return' in sw.text                              # money, sign-in and voice never come from the cache
    page = c.get("/").text; assert '<link rel="manifest" href="/manifest.webmanifest">' in page and 'register("/sw.js")' in page

def test_older_databases_get_upi_reference_numbers():
    path = os.path.join(tempfile.mkdtemp(), "old2.db"); d = sqlite3.connect(path)
    d.executescript("create table transfers(id text primary key, pending_id text, from_account text, to_account text, amount integer, status text, created real);")
    vaani.migrate(d); assert "rrn" in [r[1] for r in d.execute("pragma table_info(transfers)")]; d.close()

def test_a_payment_comes_with_a_receipt_naming_the_payee_at_the_bank():
    h = login(); m = me(h); assert m["vpa"] == "9000000001@vaani" and re.fullmatch(r"X+\d{4}", m["masked"]), m
    say(h, "Send 500 rupees to 98476 54321"); r = say(h, "yes"); pend = r["pending"]["id"]
    rc = pay(h, pend, "2468")["receipt"]
    assert rc["status"] == "success" and rc["amount"] == 500 and rc["to"] == "Priya Nair" and rc["to_vpa"] == "9847654321@vaani", rc
    assert rc["rrn"] == rrn_of(pend) and rc["vpa"] == "9000000001@vaani" and rc["masked"] == m["masked"] and rc["from"] == m["account"], rc
    say(h, "Send 100 rupees to 6000000002"); r = say(h, "yes"); rc = pay(h, r["pending"]["id"], "2468")["receipt"]
    assert rc["status"] == "declined" and rc["to"] == "Test Payee Declined" and not rc["rrn"], rc
    say(h, "Send 100 rupees to 6000000001"); r = say(h, "yes"); r = pay(h, r["pending"]["id"], "0000")
    assert r["result"] == "badpin" and r["receipt"] is None, r

def test_the_page_is_told_what_vaani_is_talking_about():
    h = login(); add_mine(h, [{"name": "Electricity Office", "tel": ["98476 54321"]}])
    assert say(h, "What is my balance?")["show"] == "balance"
    assert say(h, "Last transactions")["show"] == "history"
    r = say(h, "Send 300 rupees to Electricity Office"); p = r["payee"]
    assert p["name"] == "Electricity Office" and p["bank_name"] == "Priya Nair" and p["differs"] and p["mine"], p
    assert p["last4"] == "4321" and p["vpa"] == "9847654321@vaani" and p["amount"] == 300, p
    r = say(h, "yes"); assert r["needs_pin"] and r["payee"]["bank_name"] == "Priya Nair", r
    say(h, "cancel"); r = say(h, "Send 100 rupees to Ashok Kumar"); p = r["payee"]
    assert p["name"] == "Ashok Kumar" and not p["differs"] and not p["mine"] and len(p["last4"]) == 4, p
    assert say(h, "no")["payee"] is None

def test_opening_the_app_again_forgets_an_unanswered_question():
    h = login(); assert say(h, "Send 300 rupees to Ashok Kumar")["state"] == "VERIFY"
    r = c.post("/api/turn", json={"start": True}, headers=h).json()   # the app is opened again: "What would you like to do today?"
    assert r["state"] == "IDLE" and r["payee"] is None, r
    r = say(h, "yes"); assert not r["needs_pin"] and r["state"] == "IDLE", r

# ---------- Hindi and Hinglish ----------
def test_hindi_and_hinglish_are_understood_and_answered_in_hindi():
    h = login(lang="hi")
    r = say(h, "मेरा बैलेंस कितना है?"); assert r["show"] == "balance" and "बैलेंस" in r["say"] and r["say_en"].startswith("The balance"), r
    assert say(h, "mera balance kitna hai")["show"] == "balance"                     # Hinglish, in Latin letters
    r = say(h, "प्रिया नायर को पांच सौ रुपये भेजो"); p = r["payee"]                  # a Kerala name written in Devanagari
    assert r["state"] == "VERIFY" and p["name"] == "Priya Nair" and p["amount"] == 500, r
    r = say(h, "हां"); assert r["needs_pin"] and "500 रुपये" in r["say"], r
    r = pay(h, r["pending"]["id"], "2468"); assert r["result"] == "success" and "भेज दिए गए" in r["say"], r
    r = say(h, "Ashok Kumar ko 412 rupaye bhejo"); assert r["payee"]["name"] == "Ashok Kumar" and r["payee"]["amount"] == 412, r
    assert say(h, "nahi ji")["state"] == "IDLE"                                       # a polite no is still no
    say(h, "Ashok Kumar ko 412 rupaye bhejo"); assert say(h, "मत भेजो")["state"] == "IDLE"   # "don't send" is not a yes
    r = say(h, "पिछले लेन-देन बताओ"); assert r["show"] == "history" and "Priya Nair को 500 रुपये, सफल" in r["say"], r

@pytest.mark.parametrize("said,rupees", [("पांच सौ रुपये", 500), ("paanch sau", 500), ("ढाई सौ", 250), ("डेढ़ हज़ार", 1500), ("साढ़े तीन सौ", 350),
    ("पौने पांच सौ", 475), ("do hazaar teen sau", 2300), ("teen sau pachaas", 350), ("5 हज़ार", 5000), ("pandrah sau", 1500),
    ("Priya Das ko 300 bhejo", 300), ("Priya Das ko paanch sau bhej do", 500), ("bhej do", None), ("ek baar aur", None), ("das rupaye", 10)])
def test_hindi_amounts(said, rupees):   # "bhej do" (do = give), "ek baar" (once) and Priya Das are not numbers
    assert vaani.amount(said) == rupees

def test_hindi_can_be_chosen_at_sign_up_in_settings_or_by_voice():
    h = login(lang="hi"); assert "स्वागत" in c.post("/api/turn", json={"start": True}, headers=h).json()["say"]
    r = c.post("/api/profile/settings", json={"lang": "hi", "speak": "mixed"}, headers=h).json(); assert (r["lang"], r["speak"]) == ("hi", "mixed")   # Hinglish
    assert say(h, "English mein baat karo")["say"] == "Okay, I will reply in English."
    assert c.get("/api/me", headers=h).json()["speak"] == "en"                       # and is now heard in English, not as Manglish
    r = say(h, "change language to Hindi"); assert r["lang"] == "hi" and "हिंदी" in r["say"], r
    assert say(h, "Hindi")["say"].startswith("मैं हिंदी में ही"), "a language name alone keeps the language"
    assert say(login(mob="9000000002"), "change language from English to Hindi")["lang"] == "hi"   # the language named last

def test_a_phone_contact_saved_in_hindi_is_found_and_checked_at_the_bank():
    h = login(lang="hi"); add_mine(h, [{"name": "बिजली ऑफिस", "tel": ["98476 54321"]}])
    r = say(h, "बिजली ऑफिस को 300 भेजो"); p = r["payee"]
    assert p["differs"] and p["bank_name"] == "Priya Nair" and p["amount"] == 300 and r["say"].startswith("ध्यान दीजिए"), r

# ---------- "Only my voice": the on-device voice check's files ----------
@pytest.mark.parametrize("name,kind", [("voiceid.js", "javascript"), ("ort.wasm.min.js", "javascript"), ("ort-wasm-simd-threaded.mjs", "javascript"),
                                       ("ort-wasm-simd-threaded.wasm", "application/wasm"), ("wespeaker-resnet34-LM.onnx", "")])
def test_the_voice_check_runs_from_this_server(name, kind):   # module scripts and WebAssembly are refused by browsers without their proper types
    r = c.head("/static/voice/" + name)
    assert r.status_code == 200 and kind in r.headers["content-type"], (name, r.headers.get("content-type"))
    if name.endswith(".onnx"): assert int(r.headers["content-length"]) > 20_000_000


# ---------- a name that is not in the contacts: Vaani asks for the number and shows the UPI ID before paying ----------
def test_a_name_not_in_the_contacts_asks_for_the_number_and_shows_the_upi_id():
    h = login()
    r = say(h, "Send 500 rupees to Ramesh"); assert r["state"] == "ASK_NUMBER" and "Ramesh's ten digit mobile number" in r["say"] and not r["pending"], r["say"]
    r = say(h, "98476 543"); assert r["state"] == "ASK_NUMBER" and "I heard 8 digits" in r["say"], r["say"]
    r = say(h, "98476 54321"); assert "You asked for Ramesh" in r["say"] and "registered on UPI to Priya Nair" in r["say"], r["say"]   # the bank's name, and the mismatch
    assert (r["payee"]["vpa"], r["payee"]["bank_name"], r["payee"]["amount"]) == ("9847654321@vaani", "Priya Nair", 500)
    r = say(h, "yes"); assert r["needs_pin"] and "500" in r["say"], r["say"]
    r = pay(h, r["pending"]["id"], "2468"); assert r["ok"] and r["receipt"]["to_vpa"] == "9847654321@vaani", r["say"]
    r = say(h, "Send 100 rupees to Payee"); assert r["state"] == "ASK_NUMBER", r["say"]
    r = say(h, "6000000001"); assert "on UPI as Test Payee Success" in r["say"] and r["payee"]["vpa"] == "6000000001@vaani", r["say"]   # the same person: no warning
    say(h, "no")

def test_asking_for_a_number_can_be_cancelled_and_works_in_hindi_and_after_who():
    h = login(lang="hi")
    r = say(h, "Ramesh ko 500 rupaye bhejo"); assert r["state"] == "ASK_NUMBER" and "Ramesh" in r["say"] and "मोबाइल नंबर" in r["say"], r["say"]
    r = say(h, "नहीं"); assert r["state"] == "IDLE" and not r["pending"], r["say"]
    r = say(h, "पैसे भेजो"); assert r["state"] == "ASK_PAYEE", r["say"]
    r = say(h, "Ramesh"); assert r["state"] == "ASK_NUMBER", r["say"]
    r = say(h, "मेरा बैलेंस कितना है"); assert r["state"] == "IDLE" and "12,450" in r["say"], r["say"]   # another question: answered, not taken as a number
    say(h, "Ramesh ko 500 rupaye bhejo"); assert say(h, "hmm")["state"] == say(h, "hmm")["state"] == "ASK_NUMBER"
    assert say(h, "hmm")["state"] == "IDLE"                                    # asked three times: Vaani stops asking

def test_a_number_already_in_the_contacts_keeps_its_saved_name():
    h = login(); add_mine(h, PHONE)
    say(h, "Send 100 rupees to Ramu"); r = say(h, "98470 12345"); assert "Amma" in r["say"] and r["state"] == "VERIFY", r["say"]
    assert "Amma" in [x["name"] for x in c.get("/api/contacts/mine", headers=h).json()["items"]]

# ---------- sign-in codes: one interface, the demo code until an SMS provider is set up (otp.py) ----------
def test_the_sign_in_code_comes_from_a_replaceable_sender(monkeypatch):
    otp = vaani.otp
    r = c.post("/api/auth/otp", json={"mobile": "9123456780"}).json()
    assert (r["to"], r["demo_code"], r["real_sms"]) == ("XXXXXX6780", "1234", False)
    assert otp.make_otp({"VAANI_OTP": "sms"}).key == "demo"                      # not set up yet: the demo code, never a broken sign-in
    class Sms(otp.OtpSender):                                                     # what an SMS provider looks like: two methods
        key, real_sms = "fake", True
        def send(self, mobile): return otp.Sent(otp.masked(mobile), None)
        def check(self, mobile, code): return code == "424242"
    monkeypatch.setattr(vaani, "OTP_SENDER", Sms())
    r = c.post("/api/auth/otp", json={"mobile": "9123456780"}).json(); assert r["demo_code"] is None and "sent by SMS to XXXXXX6780" in r["note"]
    bad = c.post("/api/auth/verify", json={"mobile": "9123456780", "otp": "1234"}); assert bad.status_code == 400 and "1234" not in bad.text
    assert c.post("/api/auth/verify", json={"mobile": "9123456780", "otp": "424242"}).json()["token"]

# ---------- a real bank: one class implementing both interfaces, and nothing else changes (upi.py) ----------
def test_a_real_bank_plugs_in_by_implementing_the_two_interfaces(monkeypatch):
    calls = []
    class Bank(upi.UPIRail, upi.PayerBank):           # what an NPCI integration looks like: five methods, two flags
        key, label, test_money, money_in_vaani, pin_at_bank, handle = "bank", "Bank UPI", False, False, True, "okbank"
        def __init__(self): self.bal = {"ACC1": 9000}
        def accounts(self, mobile): calls.append(("accounts", mobile)); return [upi.BankAccount("ACC1", "Savings", "XXXXXX7788", "Bank of Test")]
        def balance(self, mobile, account, cred=""): return self.bal.get(account)
        def resolve(self, handle): return upi.Payee(handle, "ravi@okbank", "RAVI KUMAR", "Bank of Test") if handle == "9811111111" else None
        def pay(self, order):
            calls.append(("pay", order.account, order.cred, order.amount))
            if order.cred != "1357": return upi.PayResult(upi.FAILED, code="ZM", reason="incorrect UPI PIN")
            self.bal[order.account] -= order.amount; return upi.PayResult(upi.SUCCESS, "612345678901", "00")
        def status(self, txn_id): raise AssertionError("not needed")
    monkeypatch.setattr(vaani, "RAIL", Bank())
    r = c.post("/api/auth/verify", json={"mobile": "9811100000", "otp": "1234"}).json(); h = {"x-token": r["token"]}
    assert [(a["id"], a["masked"], a["bank"]) for a in r["accounts"]] == [("ACC1", "XXXXXX7788", "Bank of Test")]
    assert r["pin_at_bank"] and c.post("/api/profile/register", json={"name": "Asha", "lang": "en", "primary_account": "ACC1"}, headers=h).status_code == 200   # no Vaani PIN
    m = me(h); assert (m["balance"], m["masked"], m["vpa"]) == (9000, "XXXXXX7788", "9811100000@okbank"), m
    assert "9,000 rupees" in say(h, "what is my balance")["say"]
    r = say(h, "send 250 rupees to 98111 11111"); assert "RAVI KUMAR" in r["say"], r["say"]
    r = pay(h, say(h, "yes")["pending"]["id"], "1357"); assert r["ok"] and ("pay", "ACC1", "1357", 250) in calls, r["say"]   # the PIN goes to the bank
    assert me(h)["balance"] == 8750 and ledger() == (0, 0) and "8,750" in r["say"]          # the bank moved it: Vaani only keeps its record
    say(h, "send 100 rupees to 98111 11111"); r = pay(h, say(h, "yes")["pending"]["id"], "0000")
    assert not r["ok"] and "UPI PIN was not correct" in r["say"] and me(h)["balance"] == 8750, r["say"]   # the bank's answer, said plainly
    with vaani.closing(vaani.db()) as d: assert not d.execute("select 1 from accounts where owner_mobile='9811100000' and kind='demo'").fetchone()   # no test accounts made
    Bank.balance = lambda self, mobile, account, cred="": None                  # a bank that needs the UPI PIN for the balance
    assert "only after you enter your UPI PIN" in say(h, "what is my balance")["say"]
    r = pay(h, (say(h, "send 50 rupees to 98111 11111"), say(h, "yes"))[1]["pending"]["id"], "1357"); assert r["ok"] and "ends in 8901" in r["say"] and "balance" not in r["say"], r["say"]

# ---------- Settings, "Clear all my data": start fresh ----------
def test_clear_all_my_data_starts_fresh_with_the_starting_balance():
    h = login(); assert add_mine(h, [{"name": "Meera Thomas", "tel": ["9847012345"]}])["added"] == 1
    pend = start_pay(h); assert pay(h, pend, "2468")["ok"] and me(h)["balance"] == 12450 - 412
    assert "Ashok" in str(c.get("/api/history", headers=h).json()) and len(c.get("/api/contacts/mine", headers=h).json()["items"]) == 1
    r = c.post("/api/profile/clear", headers=h).json(); assert r["ok"] and r["carry"]
    assert c.get("/api/me", headers=h).status_code == 403                     # the sign-up is gone
    v = c.post("/api/auth/verify", json={"mobile": "9000000001", "otp": "1234"}).json(); assert v["registered"] is False
    h = login(); assert me(h)["balance"] == 12450                               # test money back where it started
    assert c.get("/api/contacts/mine", headers=h).json()["items"] == []
    hist = c.get("/api/history", headers=h); assert hist.status_code == 200 and "Ashok" not in str(hist.json())
def test_a_server_copy_with_the_old_data_forgets_it_when_the_phone_says_cleared():
    h = login(); pend = start_pay(h); r = pay(h, pend, "2468"); old = r["carry"]       # the state a second server copy would hold
    mark = c.post("/api/profile/clear", headers=h).json()["carry"]
    new_server(); c.post("/api/auth/verify", json={"mobile": "9000000001", "otp": "1234"}, headers={"x-carry": old})
    assert c.post("/api/auth/verify", json={"mobile": "9000000001", "otp": "1234"}).json()["registered"]   # that copy still has it
    v = c.post("/api/auth/verify", json={"mobile": "9000000001", "otp": "1234"}, headers={"x-carry": mark}).json()
    assert v["registered"] is False                                             # the phone's "cleared" note wipes it there too
    h = login(); hm = dict(h, **{"x-carry": mark}); assert me(hm)["balance"] == 12450   # a new sign-up after clearing is kept
    assert vaani.forget("9000000001", before=0) is False
def test_a_forged_cleared_note_is_ignored():
    h = login(); data = __import__("base64").urlsafe_b64encode(__import__("zlib").compress(b'{"m":"9000000001","cleared":9e12}')).decode()
    c.post("/api/auth/verify", json={"mobile": "9000000001", "otp": "1234"}, headers={"x-carry": data + ".0000"})
    assert me(h)["name"]
