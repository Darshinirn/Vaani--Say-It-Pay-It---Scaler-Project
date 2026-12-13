"""One-time codes for signing in: one small interface, the demo code until an SMS provider is set up.

    send(mobile)         send a code to this number; says where it went, and the code itself only in the demo
    check(mobile, code)  is this the code that was sent?

Senders in this file (choose with VAANI_OTP):
    demo    DemoOtp    the default. No SMS goes out; every number's code is 1234 and the page shows it.
    sms     SmsOtp     where a real SMS provider goes. Not set up: it raises NotImplementedError.

Why no real SMS in the prototype: in India, SMS to Indian numbers must use a sender ID and message template registered
on the operators' DLT platform, which needs a registered business and takes days. Twilio's trial sends only to numbers
you verify first, and Firebase phone sign-in needs a billing account. See DEVELOPERS.md, "Sign-in codes (OTP)".

A real UPI app also binds the phone: the app sends an SMS from the phone's own SIM to the bank's number, which proves
the SIM is in this phone. That is part of the bank's SDK (see upi.NPCIUPI), not of this sign-in code.
"""
from __future__ import annotations

import hmac
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Sent:
    to: str                       # where the code went, as the page shows it: XXXXXX3210
    demo_code: Optional[str]      # the code itself, only when no SMS was sent (demo); never for a real SMS


class OtpSender(ABC):
    key = "abstract"
    real_sms = False
    ready = True                  # False until the sender's two methods are written

    @abstractmethod
    def send(self, mobile: str) -> Sent:
        """Send a one-time code to this 10-digit mobile number."""

    @abstractmethod
    def check(self, mobile: str, code: str) -> bool:
        """True if `code` is the code sent to this number, and still valid."""

    def describe(self) -> dict: return {"otp": self.key, "real_sms": self.real_sms}


def masked(mobile: str) -> str: return "XXXXXX" + (mobile or "")[-4:]


class DemoOtp(OtpSender):
    """No SMS: the code is always 1234, and the page says so. Works on every server copy without shared memory."""
    key, CODE = "demo", "1234"

    def send(self, mobile): return Sent(masked(mobile), self.CODE)
    def check(self, mobile, code): return hmac.compare_digest(str(code or ""), self.CODE)


class SmsOtp(OtpSender):
    """Where a real SMS provider goes. Two calls, both from the provider's own API:
        send   their "send verification" call (or: make a random 6-digit code, keep only its hash with a 5-minute
               expiry, and send it through an SMS gateway with your DLT-approved template)
        check  their "check verification" call (or: compare with the kept hash, once, and count wrong tries)
    Keys come from the environment, like the UPI rails' keys, and never reach the page.
    """
    key, real_sms, ready = "sms", True, False      # set ready = True once send() and check() call your provider

    def send(self, mobile): raise NotImplementedError("set up an SMS provider first (DEVELOPERS.md)")
    def check(self, mobile, code): raise NotImplementedError("set up an SMS provider first (DEVELOPERS.md)")


SENDERS = {DemoOtp.key: DemoOtp, SmsOtp.key: SmsOtp}


def make_otp(env=os.environ) -> OtpSender:
    """The sender named by VAANI_OTP (default: demo). One that is not set up falls back to the demo, so sign-in keeps working."""
    key = (env.get("VAANI_OTP") or "demo").strip().lower()
    sender = SENDERS.get(key, DemoOtp)()
    if not sender.ready: print(f"[vaani] OTP sender '{key}' is not set up; using the demo code"); return DemoOtp()
    return sender
