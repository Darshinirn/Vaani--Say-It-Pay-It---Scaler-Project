"""Acceptance tests for Vaani v3 (14 mandatory scenarios, safety checks, language preferences, Whisper endpoints). Run: pytest -q"""
import os, tempfile
os.environ["VAANI_DB"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["VAANI_ALLOW_RESET"] = "1"
import pytest, sqlite3
from fastapi.testclient import TestClient
import app as vaani

c = TestClient(vaani.app)
@pytest.fixture(autouse=True)
def fresh(): c.post("/api/reset"); vaani.EXPIRY = 300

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
