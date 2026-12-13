"""VAANI_UPI_PEOPLE: payees listed on the server with their real UPI ID, shown when their number is typed or said.
Run: pytest -q test_upi_people.py. The people here are made up."""
import os, tempfile
os.environ.setdefault("VAANI_DB", os.path.join(tempfile.mkdtemp(), "t.db"))
os.environ["VAANI_ALLOW_RESET"] = "1"
import pytest
from fastapi.testclient import TestClient
import app as vaani, upi

LIST = """9123456780, Asha Menon, asha.menon@okaxis, Axis Bank
+91 98950 11223 | Ravi Shankar | 9895011223@ybl | State Bank of India
not a number, Nobody, nobody@upi; 9000011111, No UPI ID"""
c = TestClient(vaani.app)


@pytest.fixture(autouse=True)
def listed_rail():
    c.post("/api/reset"); vaani.PAYEES.clear(); old = vaani.RAIL
    vaani.RAIL = upi.make_rail(registry=lambda m: vaani.DIR_MOB[m]["name"] if m in vaani.DIR_MOB else None, env={"VAANI_UPI_PEOPLE": LIST})
    yield
    vaani.RAIL = old; vaani.PAYEES.clear()


def login(mob="9000000001"):
    r = c.post("/api/auth/verify", json={"mobile": mob, "otp": "1234"}).json(); h = {"x-token": r["token"]}
    if not r["registered"]:
        b = {"name": r["name"], "lang": "en", "primary_account": r["accounts"][0]["id"], "pin": "2468"}
        assert c.post("/api/profile/register", json=b, headers=h).status_code == 200
    return h


def test_the_list_is_read_and_bad_entries_are_skipped():
    people = upi.ListedUPI.parse(LIST)
    assert people["9123456780"].vpa == "asha.menon@okaxis" and people["asha.menon@okaxis"].name == "Asha Menon"
    assert people["9895011223"].bank == "State Bank of India"          # +91 and spaces are fine
    assert "9000011111" not in people and len({p.vpa for p in people.values()}) == 2
    assert upi.ListedUPI.parse("") == {} and isinstance(upi.make_rail(env={}), upi.SandboxUPI)


def test_a_listed_number_shows_its_real_upi_id_and_the_rest_stay_in_the_sandbox():
    r = vaani.RAIL
    assert isinstance(r, upi.LookupSandbox) and r.describe()["lookup"] == "listed"
    p = r.resolve("9123456780"); assert (p.vpa, p.name, p.bank) == ("asha.menon@okaxis", "Asha Menon", "Axis Bank")
    assert r.resolve("asha.menon@okaxis").name == "Asha Menon"
    q = r.resolve("9048001339"); assert q.vpa == "9048001339@vaani" and q.name == ""      # not listed: the sandbox answers
    assert r.resolve("9847654321").name == vaani.DIR_MOB["9847654321"]["name"]           # the demo directory is unchanged


def test_paying_a_listed_number_by_voice_names_the_real_upi_id_and_stays_test_money():
    h = login(); say = lambda t: c.post("/api/turn", json={"text": t, "confidence": 1.0}, headers=h).json()
    r = say("send 300 rupees to 91234 56780"); assert "Asha Menon" in r["say"] and "6780" in r["say"], r["say"]
    look = c.get("/api/upi/resolve", params={"handle": "9123456780"}, headers=h).json()
    assert look["vpa"] == "asha.menon@okaxis" and look["bank"] == "Axis Bank"
    r = say("yes"); assert r["needs_pin"], r["say"]
    paid = c.post("/api/pay/confirm", json={"pending_id": r["pending"]["id"], "pin": "2468"}, headers=h).json()
    assert paid["ok"] and c.get("/api/me", headers=h).json()["balance"] == 12450 - 300     # only Vaani's test ledger moved
