"""Turn an inbound SMS into an intent. Keyword matching is whole-message, like carrier opt-out handling."""
from __future__ import annotations

import re

# Twilio's default opt-out / opt-in / help keywords. Twilio acts on these itself, so we must
# mirror them exactly or our database drifts from what Twilio will actually deliver.
# Note CANCEL is an opt-out word, which is why our prompts use "N" to cancel a session.
OPT_OUT = {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "OPTOUT", "REVOKE"}
OPT_IN = {"START", "UNSTOP", "YES"}
HELP = {"HELP", "INFO"}

CONFIRM = {"Y", "YES", "YEP", "YEAH", "CONFIRM", "CONFIRMED", "OK", "OKAY", "👍", "C"}
DECLINE = {"N", "NO", "NOPE"}
RESCHEDULE = {"R", "RESCHEDULE", "MOVE", "CHANGE"}

_RESCHEDULE_PHRASES = re.compile(
    r"\b(resched\w*|can'?t make it|cannot make it|move (my|the) (session|appointment|booking)|"
    r"different (time|day)|push it back)\b", re.I)
_CONFIRM_PHRASES = re.compile(r"^(yes|yep|yeah|confirm(ed)?)\b.{0,40}(see you|thanks|thank you|cheers)?", re.I)


def normalise(body: str) -> str:
    return re.sub(r"[\s.!]+", " ", body or "").strip().upper()


def classify(body: str, *, opted_out: bool) -> str:
    """Return one of: opt_out, opt_in, help, confirm, decline, reschedule, other."""
    word = normalise(body)
    if word in OPT_OUT:
        return "opt_out"
    if opted_out and word in OPT_IN:
        return "opt_in"
    if word in HELP:
        return "help"
    if word in CONFIRM:
        return "confirm"
    if word in DECLINE:
        return "decline"
    if word in RESCHEDULE or _RESCHEDULE_PHRASES.search(body or ""):
        return "reschedule"
    if word in OPT_IN and not opted_out:  # START from a subscribed number: treat as chat
        return "other"
    if _CONFIRM_PHRASES.match((body or "").strip()):
        return "confirm"
    return "other"
