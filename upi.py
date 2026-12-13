"""UPI for Vaani: two small interfaces, any provider behind them.

Vaani's payment engine (app.py) never talks to a bank directly. It asks the questions a UPI app asks NPCI through its
sponsor bank (PSP), and each method below is one NPCI UPI API:

    PayerBank: the user's own bank
      accounts(mobile)          which accounts can this mobile pay from?         ReqListAccount
      balance(mobile, account)  how much is in it?                               ReqBalEnq
    UPIRail: the UPI switch
      resolve(handle)           who is this? the payee's bank-registered name    ReqValAdd (or the UPI Number mapper)
      pay(order)                move the money: SUCCESS / FAILED / PENDING       ReqPay
      status(txn_id)            what happened to an earlier payment?             ReqChkTxn

Implementations in this file (choose with VAANI_UPI_RAIL):
    sandbox    SandboxUPI    the default. Vaani's own UPI switch for test money: no keys, works offline. The payer's
                             accounts are Vaani's test bank (TestBank in app.py), and the money moves in Vaani's ledger.
    cashfree   CashfreeUPI   Cashfree Payouts sandbox (or production, with production keys): real HTTP calls for the
                             payee side; the payer's accounts are still Vaani's test bank.
    npci       NPCIUPI       where a sponsor-bank (PSP) integration with NPCI goes: one class that is both the rail and
                             the payer's bank. Every method names its NPCI API and raises NotImplementedError until then.

Real names with test money (VAANI_UPI_LOOKUP=cashfree, on the sandbox rail): LookupSandbox asks a real provider whose
number it is (the payee's actual UPI ID and bank-registered name), while every payment stays test money in Vaani.

Two class attributes tell the engine what the rail does itself:
    money_in_vaani   True: the test money lives in Vaani's database, so Vaani's ledger moves it and Vaani's test bank
                     answers accounts() and balance(). False: the bank holds the money; Vaani keeps only its own record.
    pin_at_bank      True: the bank checks the UPI PIN. Vaani never stores one; the PIN (on a phone, the encrypted block
                     from NPCI's Common Library) travels in PayOrder.cred. False: Vaani checks its own test PIN.

Plugging in a real bank is one subclass of both interfaces: app.py, the voice flow and the page do not change.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, Optional

SUCCESS, FAILED, PENDING = "SUCCESS", "FAILED", "PENDING"
MOBILE = re.compile(r"[6-9]\d{9}")
VPA = re.compile(r"[a-z0-9][a-z0-9._-]{1,255}@[a-z][a-z0-9]{1,63}")


def is_mobile(x: str) -> bool: return bool(MOBILE.fullmatch(x or ""))
def is_vpa(x: str) -> bool: return bool(VPA.fullmatch((x or "").strip().lower()))


@dataclass(frozen=True)
class Payee:
    handle: str            # what was looked up: a mobile number or a UPI ID
    vpa: str               # the UPI ID the money goes to
    name: str              # the name registered at the payee's bank; "" when the rail cannot tell (sandbox only)
    bank: str = ""
    ref: str = ""          # a rail's own token from the lookup, if it needs one to pay (kept opaque)


@dataclass(frozen=True)
class BankAccount:
    ref: str               # the bank's id for this account (sandbox: Vaani's account id; NPCI: the account reference)
    label: str             # Savings, Salary, Pension...
    masked: str            # XXXXXX1234: all a UPI app ever shows of the account number
    bank: str = ""
    balance: Optional[int] = None   # only Vaani's test bank shows it before the PIN; a real bank says it after ReqBalEnq


@dataclass(frozen=True)
class PayOrder:
    txn_id: str            # Vaani's id for this payment. The same id on every retry, so a rail never pays twice.
    payer: str             # the payer's UPI ID
    payee: Payee
    amount: int            # whole rupees
    note: str = "Vaani"
    account: str = ""      # the payer's account (BankAccount.ref) the money leaves
    cred: str = ""         # for a rail with pin_at_bank: the UPI PIN credential the bank checks. Empty otherwise.


@dataclass(frozen=True)
class PayResult:
    status: str            # SUCCESS, FAILED, or PENDING (no final answer yet: never pay again, ask status())
    rrn: str = ""          # the 12-digit UPI reference number (RRN / UTR) once the money has moved
    code: str = ""         # NPCI-style response code: 00 success, U30 declined, ...
    reason: str = ""


class UPIError(Exception):
    """The rail could not be reached or gave an answer Vaani cannot read. The caller decides what is safe."""


class PayerBank(ABC):
    """The payer's own bank: which accounts they can pay from, and what is in them."""

    @abstractmethod
    def accounts(self, mobile: str) -> list:
        """BankAccount list for the accounts linked to this mobile number (NPCI ReqListAccount). Raises UPIError."""

    @abstractmethod
    def balance(self, mobile: str, account: str, cred: str = "") -> Optional[int]:
        """Whole rupees in that account (NPCI ReqBalEnq), or None when the bank needs the UPI PIN first. Raises UPIError."""


class UPIRail(ABC):
    """What Vaani needs from UPI. Subclass it to plug in a provider."""
    key = "abstract"       # the VAANI_UPI_RAIL value
    label = "UPI"          # shown and said to users
    test_money = True      # False only for a rail that moves real money
    money_in_vaani = True  # the money lives in Vaani's test bank and ledger (see the top of this file)
    handle = "vaani"       # the payer's UPI ID is <mobile>@<handle>
    pin_at_bank = False    # the bank checks the UPI PIN, carried in PayOrder.cred

    @abstractmethod
    def resolve(self, handle: str) -> Optional[Payee]:
        """A 10-digit mobile number (UPI number) or a UPI ID -> the payee, or None if it is not on UPI. Raises UPIError."""

    @abstractmethod
    def pay(self, order: PayOrder) -> PayResult:
        """Move the money. Must be idempotent on order.txn_id. Raises UPIError when the outcome is unknown."""

    @abstractmethod
    def status(self, txn_id: str) -> PayResult:
        """The final (or still PENDING) result of an earlier pay(). Raises UPIError."""

    def describe(self) -> dict: return {"rail": self.key, "label": self.label, "test_money": self.test_money, "pin_at_bank": self.pin_at_bank}


def rrn_for(txn_id: str) -> str:
    """A 12-digit UPI reference number: the year's last digit, then 11 digits fixed by the payment id, so every
    server copy (and every status check) gives the same number for the same payment."""
    return f"{time.gmtime().tm_year % 10}{int(hashlib.sha256(txn_id.encode()).hexdigest()[:16], 16) % 10**11:011d}"


class SandboxUPI(UPIRail):
    """Vaani's built-in UPI switch for test money.

    Every Indian mobile number has a test UPI account, <mobile>@vaani. The bank-registered name is known only for the
    people and shops in Vaani's demo directory (passed in as `registry`) and for these test payees, which behave like
    a payment gateway's test mode:
        6000000001  Test Payee Success   always succeeds
        6000000002  Test Payee Declined  the receiving bank declines (U30)
        6000000003  Test Payee Pending   no answer at first (PENDING); settles as a success on the status check
    The money itself moves in Vaani's ledger (app.py records every SUCCESS), so the sandbox keeps no state of its own.
    """
    key, label = "sandbox", "Vaani UPI sandbox"
    HANDLE, BANK = "vaani", "Vaani Sandbox Bank"
    TEST = {"6000000001": ("Test Payee Success", SUCCESS), "6000000002": ("Test Payee Declined", FAILED),
            "6000000003": ("Test Payee Pending", PENDING)}

    def __init__(self, registry: Callable[[str], Optional[str]] = lambda mobile: None):
        self.registry = registry

    def _mobile(self, handle: str) -> str:
        h = (handle or "").strip().lower()
        if h.endswith("@" + self.HANDLE): h = h[: -len(self.HANDLE) - 1]
        return h if is_mobile(h) else ""

    def resolve(self, handle):
        m = self._mobile(handle)
        if not m: return None                       # another bank's UPI ID: not reachable from the sandbox
        name = self.TEST[m][0] if m in self.TEST else (self.registry(m) or "")
        return Payee(handle, f"{m}@{self.HANDLE}", name, self.BANK)

    def pay(self, order):
        m = self._mobile(order.payee.vpa)
        if not m: return PayResult(FAILED, code="ZH", reason="invalid UPI ID")
        outcome = self.TEST.get(m, ("", SUCCESS))[1]
        if outcome == FAILED: return PayResult(FAILED, code="U30", reason="the receiving bank declined it")
        if outcome == PENDING: return PayResult(PENDING, code="RB", reason="the bank has not confirmed yet")
        return PayResult(SUCCESS, rrn_for(order.txn_id), "00")

    def status(self, txn_id):
        return PayResult(SUCCESS, rrn_for(txn_id), "00")   # a pending sandbox payment settles on the first check


class NPCIUPI(UPIRail, PayerBank):
    """Where a real UPI integration goes, once a sponsor bank (PSP) connects Vaani to NPCI's UPI switch.

    One class is both the rail and the payer's bank. Each method is one NPCI UPI API, carried by the sponsor bank's SDK
    or API gateway; fill in the five bodies and set VAANI_UPI_RAIL=npci. What changes for real money:
      * the UPI PIN is typed into NPCI's Common Library (CL) on the phone, never into Vaani's page. CL returns an
        encrypted credential block, which reaches pay() and balance() as `cred`; the issuing bank checks it and answers
        ZM (wrong PIN) or Z6 (too many tries). Vaani's voice confirmation and fingerprint stay as the app's own check;
      * the bank holds the money, so Vaani's ledger records each payment but moves no balance (money_in_vaani False);
      * results can arrive later (callbacks), so pay() may return PENDING and status() settles it: the engine handles it;
      * signing up binds the device with an SMS from the phone and sets the UPI PIN with the bank (ReqRegMob).
    """
    key, label, test_money = "npci", "UPI", False
    money_in_vaani, pin_at_bank = False, True
    handle = "psp"         # your sponsor bank's UPI handle (the part after @ in your users' UPI IDs)
    TODO = "needs a sponsor bank (PSP) connection to NPCI"

    def __init__(self, psp_client=None):
        self.psp = psp_client       # the sponsor bank's client: signing keys, device binding, callbacks

    def accounts(self, mobile):     # ReqListAccount -> RespListAccount: accRefNumber, maskedAccnumber, IFSC, accType
        raise NotImplementedError(self.TODO)

    def balance(self, mobile, account, cred=""):   # ReqBalEnq with the CL credential -> RespBalEnq: balance
        raise NotImplementedError(self.TODO)

    def resolve(self, handle):      # ReqValAdd (validate address) or the UPI Number mapper -> RespValAdd: maskName, IFSC
        raise NotImplementedError(self.TODO)

    def pay(self, order):           # ReqPay (type PAY, order.cred as the credential) -> RespPay: result, errCode, custRef (the RRN)
        raise NotImplementedError(self.TODO)

    def status(self, txn_id):       # ReqChkTxn -> RespChkTxn
        raise NotImplementedError(self.TODO)


class CashfreeUPI(UPIRail):
    """Cashfree Payouts V2: a real UPI provider with a free sandbox (https://www.cashfree.com/docs/api-reference/payouts/v2).

        resolve  POST /validatePayout {transfer_id, phone | vpa}  -> account_status VALID/INVALID, name_at_bank, vpa
        pay      POST /transfers {transfer_id, transfer_amount, transfer_mode: upi, beneficiary_details}
        status   GET  /transfers?transfer_id=...                  -> status, transfer_utr (the UPI reference)

    Sandbox test payees: success@upi (name JOHN SNOW) and failure@upi; every other payee fails in the sandbox.
    Before the first call works, Cashfree has to turn on UPI payouts and validation for your account (their Support
    Form), in the sandbox too. Set VAANI_UPI_RAIL=cashfree, CASHFREE_CLIENT_ID and CASHFREE_CLIENT_SECRET (test keys
    from the Payouts dashboard); CASHFREE_BASE_URL only for production. Written from Cashfree's documentation:
    check it once with your own sandbox keys (python upi.py check success@upi).
    """
    key, label = "cashfree", "Cashfree UPI sandbox"
    SANDBOX = "https://sandbox.cashfree.com/payout"
    PAID = {"SUCCESS"}
    NOT_PAID = {"FAILED", "REJECTED", "REVERSED", "MANUALLY_REJECTED"}      # anything else (RECEIVED, QUEUED, PENDING...) is not final

    def __init__(self, client_id: str, client_secret: str, base_url: str = SANDBOX, http=None, timeout: float = 15):
        import httpx
        self.base = base_url.rstrip("/")
        self.test_money = "sandbox" in self.base
        if not self.test_money: self.label = "Cashfree UPI"
        self.http = http or httpx.Client(timeout=timeout)
        self.headers = {"x-client-id": client_id, "x-client-secret": client_secret, "x-api-version": "2024-01-01",
                        "Content-Type": "application/json"}

    @classmethod
    def from_env(cls, env=os.environ) -> "CashfreeUPI":
        cid, secret = (env.get("CASHFREE_CLIENT_ID") or "").strip(), (env.get("CASHFREE_CLIENT_SECRET") or "").strip()
        if not cid or not secret: raise UPIError("CASHFREE_CLIENT_ID and CASHFREE_CLIENT_SECRET are not set")
        return cls(cid, secret, (env.get("CASHFREE_BASE_URL") or cls.SANDBOX).strip())

    @staticmethod
    def transfer_id(txn_id: str) -> str:    # Cashfree allows letters, digits and _ , at most 40 characters
        return "VAANI_" + re.sub(r"[^A-Za-z0-9_]", "", txn_id)[:34]

    def _call(self, method: str, path: str, **kw):
        try:
            r = self.http.request(method, self.base + path, headers=self.headers, **kw)
        except Exception as e:                                              # noqa: BLE001 - timeouts, DNS, TLS: outcome unknown
            raise UPIError(f"Cashfree could not be reached: {e}") from e
        try: body = r.json()
        except ValueError: body = {}
        if r.status_code in (401, 403) or r.status_code == 429 or r.status_code >= 500:
            raise UPIError(f"Cashfree answered {r.status_code}: {body.get('message', '')}".strip())
        return r.status_code, body if isinstance(body, dict) else {}

    def _result(self, b: dict) -> PayResult:
        st, why = str(b.get("status") or "").upper(), b.get("status_description") or b.get("status_code") or ""
        if st in self.PAID: return PayResult(SUCCESS, str(b.get("transfer_utr") or ""), "00", why)
        if st in self.NOT_PAID: return PayResult(FAILED, "", str(b.get("status_code") or st), why)
        return PayResult(PENDING, "", str(b.get("status_code") or st), why)

    def resolve(self, handle):
        h = (handle or "").strip().lower()
        field = "phone" if is_mobile(h) else "vpa" if is_vpa(h) else ""
        if not field: return None
        tid = "VAANI_V_" + hashlib.sha256(f"{h}:{time.time_ns()}".encode()).hexdigest()[:30]   # one per lookup
        code, b = self._call("POST", "/validatePayout", json={"transfer_id": tid, field: h})
        if code == 422: raise UPIError("UPI validation is not turned on for this Cashfree account yet")
        if code != 200 or b.get("account_status") != "VALID": return None
        bank = str((b.get("ifsc_details") or {}).get("bank") or "").strip()     # only when "advanced details" are on
        return Payee(handle, str(b.get("vpa") or (h if field == "vpa" else "")), str(b.get("name_at_bank") or "").strip(), bank)

    def pay(self, order):
        p = order.payee
        if not p.vpa: return PayResult(FAILED, code="VPA_MISSING", reason="no UPI ID for this payee")
        name = re.sub(r"[^A-Za-z ]", "", p.name).strip()[:100] or "Vaani Payee"   # Cashfree accepts letters and spaces
        code, b = self._call("POST", "/transfers", json={
            "transfer_id": self.transfer_id(order.txn_id), "transfer_amount": float(order.amount), "transfer_mode": "upi",
            "beneficiary_details": {"beneficiary_name": name, "beneficiary_instrument_details": {"vpa": p.vpa}}})
        if code == 409: return self.status(order.txn_id)        # this transfer was sent before: ask, never pay twice
        if code in (200, 201, 202): return self._result(b)
        return PayResult(FAILED, code=str(b.get("code") or code), reason=str(b.get("message") or "Cashfree did not accept the transfer"))

    def status(self, txn_id):
        code, b = self._call("GET", "/transfers", params={"transfer_id": self.transfer_id(txn_id)})
        if code == 404: return PayResult(FAILED, code="NOT_FOUND", reason="Cashfree never received this transfer")
        if code != 200: raise UPIError(f"Cashfree answered {code}")
        return self._result(b)


class LookupSandbox(SandboxUPI):
    """Real names, test money. A number or UPI ID outside Vaani's demo is looked up on real UPI through a provider
    (today Cashfree's validatePayout, which answers with the payee's actual UPI ID and bank-registered name), while every
    payment stays test money in Vaani's ledger: nothing is ever sent to the real UPI ID.

    The demo directory's fictional people, the test payees and <mobile>@vaani IDs stay in the sandbox, so the demo
    never looks up a stranger for a made-up name. If the provider cannot answer, the sandbox does, and its bank name
    (Vaani Sandbox Bank) shows that the answer is not real.

    Choose it with VAANI_UPI_LOOKUP=cashfree plus the Cashfree keys. Real people's UPI IDs need Cashfree production
    keys (a KYC'd business account, whitelisted server IPs, usually a fee per lookup): CASHFREE_BASE_URL=
    https://api.cashfree.com/payout. Sandbox keys only know Cashfree's test payees (success@upi, 9999999999).
    """

    def __init__(self, lookup: UPIRail, registry: Callable[[str], Optional[str]] = lambda mobile: None):
        super().__init__(registry)
        self.lookup = lookup
        self.label = f"Vaani UPI sandbox, payee names from {lookup.label}"

    def _ours(self, handle: str) -> bool:     # Vaani's own test payees: answered by the sandbox, never looked up
        h, m = (handle or "").strip().lower(), self._mobile(handle)
        return h.endswith("@" + self.HANDLE) or bool(m and (m in self.TEST or self.registry(m)))

    def resolve(self, handle):
        if self._ours(handle): return super().resolve(handle)
        try:
            return self.lookup.resolve(handle)
        except UPIError as e:
            print(f"[vaani] real UPI lookup failed ({e}); the sandbox answered instead")
            return super().resolve(handle)

    def pay(self, order):
        if self._mobile(order.payee.vpa): return super().pay(order)                  # a Vaani test UPI ID
        if is_vpa(order.payee.vpa): return PayResult(SUCCESS, rrn_for(order.txn_id), "00")   # test money: nothing leaves Vaani
        return PayResult(FAILED, code="ZH", reason="invalid UPI ID")

    def describe(self): return {**super().describe(), "lookup": self.lookup.key}


class ListedUPI(UPIRail):
    """Payees written down on the server with their real UPI ID and bank-registered name, for a demo before a lookup
    provider is connected. It looks nothing up: it only knows the people listed in VAANI_UPI_PEOPLE, one per line (or
    separated by ";"): mobile, name at the bank, UPI ID, and the bank if known. For example
        9123456780, Asha Menon, asha.menon@okaxis, Axis Bank
    Keep the list in the host's settings, never in the code: these are real people's details. Anyone not listed goes to
    `then` (a real provider such as Cashfree, if one is set up) and otherwise to the sandbox (see LookupSandbox).
    Payments stay test money: nothing is ever sent to a listed UPI ID."""
    key, label = "listed", "the payee list set on the server"

    def __init__(self, people: dict, then: Optional[UPIRail] = None):
        self.people, self.then = people, then
        if then: self.label = f"{self.label}, then {then.label}"

    @staticmethod
    def parse(text: str) -> dict:
        """'mobile, name, UPI ID[, bank]' entries -> {mobile or UPI ID: Payee}. Entries that do not fit are skipped."""
        people = {}
        for n, line in enumerate(re.split(r"[;\n]", text or ""), 1):
            f = [x.strip() for x in re.split(r"[,|]", line)]
            if not any(f): continue
            d = re.sub(r"\D", "", f[0])
            d = d[2:] if len(d) == 12 and d.startswith("91") else d[1:] if len(d) == 11 and d.startswith("0") else d
            vpa = f[2].lower() if len(f) > 2 else ""
            if len(f) < 3 or not is_mobile(d) or not f[1] or not is_vpa(vpa):
                print(f"[vaani] VAANI_UPI_PEOPLE entry {n} skipped: write it as mobile, name, UPI ID, bank"); continue
            p = Payee(d, vpa, f[1][:60], f[3][:60] if len(f) > 3 else "")
            people[d] = people[vpa] = p
        return people

    def resolve(self, handle):
        p = self.people.get((handle or "").strip().lower())
        if p: return Payee(handle, p.vpa, p.name, p.bank)
        if self.then: return self.then.resolve(handle)
        raise UPIError("not on the payee list")          # LookupSandbox then answers from the sandbox

    def pay(self, order): return PayResult(FAILED, code="ZH", reason="the payee list only names payees")
    def status(self, txn_id): return PayResult(FAILED, code="ZH", reason="the payee list only names payees")


RAILS = {SandboxUPI.key: SandboxUPI, NPCIUPI.key: NPCIUPI, CashfreeUPI.key: CashfreeUPI}


def make_rail(registry: Callable[[str], Optional[str]] = lambda m: None, env=os.environ) -> UPIRail:
    """The rail named by VAANI_UPI_RAIL (default: the sandbox). A rail that cannot start falls back to the sandbox,
    and says so in its label, so a missing key never takes the app down. On the sandbox, VAANI_UPI_LOOKUP=cashfree
    looks payees up on real UPI (LookupSandbox) while the money stays test money."""
    key = (env.get("VAANI_UPI_RAIL") or "sandbox").strip().lower()
    try:
        if key == "cashfree": return CashfreeUPI.from_env(env)
        if key in RAILS and key != "sandbox": return RAILS[key]()
    except Exception as e:                                   # noqa: BLE001 - any start-up problem means: use the sandbox
        print(f"[vaani] UPI rail '{key}' could not start ({e}); using the sandbox")
    real = None
    if (env.get("VAANI_UPI_LOOKUP") or "").strip().lower() == "cashfree":   # real names and UPI IDs, test money
        try: real = CashfreeUPI.from_env(env)
        except Exception as e:                               # noqa: BLE001
            print(f"[vaani] real UPI lookup could not start ({e}); names come from the sandbox")
    people = ListedUPI.parse(env.get("VAANI_UPI_PEOPLE") or "")   # listed payees first, then the real lookup, if any
    if people: return LookupSandbox(ListedUPI(people, then=real), registry)
    if real: return LookupSandbox(real, registry)
    return SandboxUPI(registry)


if __name__ == "__main__":      # python upi.py check success@upi : one lookup with the rail your environment selects
    import sys
    rail = make_rail()
    handle = sys.argv[2] if len(sys.argv) > 2 else "success@upi"
    print(rail.describe(), "->", rail.resolve(handle))
