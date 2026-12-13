"""Claude in Vaani (claude_ai.py): unclear sentences and payment stories. Anthropic is replaced by a fake server on
the SDK's own transport, so the real request the SDK builds is checked and nothing is billed. Run: pytest -q test_claude.py"""
import json, os, tempfile
os.environ.setdefault("VAANI_DB", os.path.join(tempfile.mkdtemp(), "t.db"))
os.environ["VAANI_ALLOW_RESET"] = "1"
import anthropic, httpx2, pytest
from fastapi.testclient import TestClient
import app as vaani, claude_ai

c = TestClient(vaani.app)
KEY = "sk-ant-test-0123456789abcdefghijklmn"
SEEN = []


def fake_anthropic(answer=None, status=200):
    def handler(req):
        SEEN.append({"path": req.url.path, "key": req.headers.get("x-api-key") or req.headers.get("authorization", "").removeprefix("Bearer "), "beta": req.headers.get("anthropic-beta") or "",
                     "body": json.loads(req.content) if req.content else None})
        if status != 200:
            return httpx2.Response(status, json={"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}})
        if req.url.path.startswith("/v1/models/"):
            return httpx2.Response(200, json={"id": claude_ai.MODEL, "type": "model", "display_name": "Claude", "created_at": "2026-01-01T00:00:00Z"})
        return httpx2.Response(200, json={"id": "msg_1", "type": "message", "role": "assistant", "model": claude_ai.MODEL,
                                          "content": [{"type": "text", "text": json.dumps(answer)}], "stop_reason": "end_turn",
                                          "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})
    return lambda key, timeout=8.0: (anthropic, anthropic.Anthropic(api_key=key, max_retries=0,
                                   http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))))


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    c.post("/api/reset"); vaani.S.clear(); SEEN.clear(); monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def login(mob="9000000001"):
    r = c.post("/api/auth/verify", json={"mobile": mob, "otp": "1234"}).json(); h = {"x-token": r["token"]}
    if not r["registered"]:
        b = {"name": r["name"], "lang": "en", "primary_account": r["accounts"][0]["id"], "pin": "2468"}
        assert c.post("/api/profile/register", json=b, headers=h).status_code == 200
    return h


def say(h, text, key=KEY):
    return c.post("/api/turn", json={"text": text, "confidence": 1.0}, headers=dict(h, **({"x-claude-key": key} if key else {}))).json()


PAY_ASHOK = {"intent": "pay", "payee": "Ashok Kumar", "amount": 412, "scam": False, "scam_kind": "none"}
STORY = "my grandson's friend phoned, he is in hospital and needs 5000 now, send it to Ashok Kumar quickly"


def test_an_unclear_sentence_becomes_a_plain_payment_with_the_usual_read_back(monkeypatch):
    monkeypatch.setattr(claude_ai, "_client", fake_anthropic(PAY_ASHOK))
    h = login(); r = say(h, "I owe Ashok Kumar four hundred and twelve, settle it")
    assert "Ashok Kumar" in r["say"] and "yes or no" in r["say"], r["say"]           # the usual "is it this person?"
    r = say(h, "yes")
    assert "412" in r["say"] and r.get("needs_pin"), r["say"]                       # amount read back; the PIN is typed
    assert c.get("/api/me", headers=h).json()["balance"] == 12450                   # nothing paid without it
    assert len(SEEN) == 1 and SEEN[0]["key"] == KEY and "server-side-fallback-2026-07-01" in SEEN[0]["beta"]
    body = SEEN[0]["body"]
    assert body["model"] == "claude-opus-5-5" and body["fallbacks"] == "default" and body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema" and "settle it" in body["messages"][0]["content"]
    assert KEY not in json.dumps(r)                                    # the key never comes back to the page or the carried state


def test_a_payment_with_a_fraud_story_is_stopped(monkeypatch):
    monkeypatch.setattr(claude_ai, "_client", fake_anthropic({**PAY_ASHOK, "amount": 5000, "scam": True, "scam_kind": "story"}))
    h = login(); r = say(h, STORY)
    assert "fraud" in r["say"] and "relative in trouble" in r["say"] and "1930" in r["say"] and not r.get("pending"), r["say"]
    assert c.get("/api/me", headers=h).json()["balance"] == 12450


def test_plain_commands_never_wait_for_claude(monkeypatch):
    monkeypatch.setattr(claude_ai, "_client", fake_anthropic(PAY_ASHOK))
    h = login()
    for x in ["Send 412 rupees to Ashok Kumar", "cancel", "what is my balance", "Mera KYC block ho gaya, police ka call aaya"]:
        say(h, x)
    assert SEEN == []                                                  # no story, nothing unclear: no call, no delay


def test_without_a_key_or_when_claude_fails_vaani_answers_as_before(monkeypatch):
    h = login()
    monkeypatch.setattr(claude_ai, "_client", fake_anthropic(PAY_ASHOK))
    assert "I can check your balance" in say(h, "I owe Ashok Kumar four hundred and twelve", key="")["say"] and SEEN == []
    monkeypatch.setattr(claude_ai, "_client", fake_anthropic(status=401))
    assert "I can check your balance" in say(h, "I owe Ashok Kumar four hundred and twelve")["say"] and len(SEEN) == 1
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY); monkeypatch.setattr(claude_ai, "_client", fake_anthropic(PAY_ASHOK))
    assert "Ashok Kumar" in say(h, "I owe Ashok Kumar four hundred and twelve", key="")["say"]   # the server's key, if set


def test_check_key_from_settings(monkeypatch):
    h = login()
    monkeypatch.setattr(claude_ai, "_client", fake_anthropic())
    r = c.post("/api/claude/check", headers=dict(h, **{"x-claude-key": KEY})).json()
    assert r["ok"] and r["from"] == "phone" and SEEN[-1]["path"] == "/v1/models/claude-opus-5-5"
    monkeypatch.setattr(claude_ai, "_client", fake_anthropic(status=401))
    r = c.post("/api/claude/check", headers=dict(h, **{"x-claude-key": KEY})).json()
    assert not r["ok"] and "did not accept" in r["detail"]
    assert not c.post("/api/claude/check", headers=h).json()["ok"]     # no key anywhere
    assert c.post("/api/claude/check").status_code == 401             # signed-in users only


def test_the_meaning_becomes_one_of_vaanis_own_commands():
    M = claude_ai.Meaning
    assert M("pay", "Ashok <script>", 412, False, "none").command() == "send 412 rupees to Ashok  script"
    assert M("balance", "", 0, False, "none").command() == "balance" and M("other", "", 0, False, "none").command() == ""
    assert claude_ai.storylike(STORY.lower()) and not claude_ai.storylike("send 412 rupees to ashok kumar")


def test_settings_lets_the_user_paste_check_and_remove_a_key(monkeypatch):
    page = c.get("/").text
    assert 'id="s_ckey"' in page and 'type="password"' in page and 'id="s_ckok"' in page and 'id="s_ckdel"' in page
    assert 'if(ck&&path==="/api/turn")h["x-claude-key"]=ck' in page          # the key goes only with what was said
    assert 'k.startsWith("vaani")&&k!==CKEY' in page                         # "Clear all my data" keeps the key
    assert c.get("/api/engines").json()["claude"] is False
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY); assert c.get("/api/engines").json()["claude"] is True
