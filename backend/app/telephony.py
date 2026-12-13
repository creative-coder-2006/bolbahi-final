"""Real phone calls: a Twilio voice number drives the same conversation engine as the web phone.

Twilio calls our webhook for every turn (no Twilio credentials are needed on our side):
  POST /api/twilio/voice   a call comes in   -> role menu (1 = bookkeeper, 2 = member)
  POST /api/twilio/turn    each key press or spoken sentence -> engine -> next prompt
Speech is recognised by Twilio <Gather> in Hindi; replies are spoken with Amazon Polly (Kajal, neural)
through Twilio <Say>. Keypad digits go to the engine one at a time, exactly like the web keypad, so
PINs and the 1 = yes / 0 = no confirmations work unchanged. Every phone call lands in one fixed
sandbox group, so the dashboard link ?sandbox=<PHONE_GROUP> shows the calls live.
"""
from __future__ import annotations

import logging
import time
from urllib.parse import parse_qs
from xml.sax.saxutils import escape

from fastapi import Request
from fastapi.responses import Response

log = logging.getLogger("bolbahi.telephony")

PHONE_GROUP = "sbx-phonecalls"
LANG = "hi-IN"
VOICE = "Polly.Kajal-Neural"
HINTS = ("रेखा, गीता, सुनीता, मीना, लक्ष्मी, बचत, जमा, किस्त, किस्त दी, किश्त, हज़ार रुपये किस्त दी, कर्ज़, बैठक शुरू करो, बैठक बंद करो, नकद गिनती, "
         "सब आए हैं, सब आ गए हैं, सब लोग आ गए हैं, नहीं आई, सौ, पचास, हज़ार, धन्यवाद, मदद")
ROLE_PROMPT = "नमस्ते! बोलबही में आपका स्वागत है। बहीखाता या समूह प्रमुख के लिए 1 दबाइए। समूह की सदस्य के लिए 2 दबाइए।"
NO_INPUT = "मैं सुन रही हूँ। कृपया बोलिए, या कीपैड दबाइए।"


def _twiml(body: str) -> Response:
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>', media_type="application/xml")


def _say(text: str) -> str:
    return f'<Say voice="{VOICE}" language="{LANG}">{escape(text)}</Say>' if text else ""


def _gather(text: str, speech: bool = True) -> str:
    """Listen for one key or one sentence; the prompt can be interrupted (barge-in)."""
    inp = "dtmf speech" if speech else "dtmf"
    extra = f' language="{LANG}" speechTimeout="auto" hints="{escape(HINTS)}"' if speech else ""
    return (f'<Gather input="{inp}" numDigits="1" finishOnKey="" timeout="8" action="/api/twilio/turn" '
            f'method="POST" actionOnEmptyResult="true"{extra}>{_say(text)}</Gather>')


def _gather_pin(text: str, digits: int) -> str:
    """While a PIN is expected, Twilio collects all its digits in ONE request: keys pressed during a
    webhook round trip are otherwise lost (seen on a real call: only 1, 3, 5 of 12345 arrived).
    DTMF only, so no speech-recognition charge either; # submits early."""
    return (f'<Gather input="dtmf" numDigits="{digits}" finishOnKey="#" timeout="10" action="/api/twilio/turn" '
            f'method="POST" actionOnEmptyResult="true">{_say(text)}</Gather>')


def _pin_len(session: dict) -> int:
    return 4 if session.get("mode") == "member" else 5


def _respond(r) -> Response:
    """Next TwiML for an engine turn: hang up, collect a PIN, or listen for one key / one sentence."""
    if r.state == "ENDED":
        return _twiml(_say(r.speech) + "<Hangup/>")
    sess = r.session or {}
    if sess.get("awaiting") == "pin":
        return _twiml(_gather_pin(r.speech, _pin_len(sess)))
    return _twiml(_gather(r.speech))


async def _form(request: Request) -> dict:
    raw = (await request.body()).decode("utf-8", "replace")
    return {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}


def register(app, conv, store, ensure_group) -> None:
    def mapping(call_sid: str) -> dict | None:
        return store.get(f"PHONECALL#{call_sid}", "MAP")

    def save(m: dict) -> None:
        store.put(m)

    @app.post("/api/twilio/voice")
    async def twilio_voice(request: Request):
        f = await _form(request)
        sid = f.get("CallSid") or f"local-{int(time.time())}"
        caller = f.get("From", "")
        ensure_group(PHONE_GROUP, create=True)
        save({"PK": f"PHONECALL#{sid}", "SK": "MAP", "call_sid": sid, "stage": "role", "session_id": None,
              "caller": ("•••" + caller[-4:]) if caller else "", "started_at": int(time.time())})
        log.info("phone call %s from %s", sid, ("•••" + caller[-4:]) if caller else "?")
        return _twiml(_gather(ROLE_PROMPT, speech=False))

    @app.post("/api/twilio/turn")
    async def twilio_turn(request: Request):
        f = await _form(request)
        m = mapping(f.get("CallSid", ""))
        if not m:                                   # unknown call: start over
            return _twiml(_gather(ROLE_PROMPT, speech=False))
        digits, said = f.get("Digits", ""), (f.get("SpeechResult") or "").strip()

        if m["stage"] == "role":
            if digits not in ("1", "2"):
                return _twiml(_gather(ROLE_PROMPT, speech=False))
            mode = "meeting" if digits == "1" else "member"
            st, _ = conv.create(mode, LANG, group_id=PHONE_GROUP)
            st.update(ui_mode="phone", role="bookkeeper" if mode == "meeting" else "member", channel="phone",
                      caller=m.get("caller", ""))
            store.put(st)
            m.update(stage="call", session_id=st["session_id"])
            save(m)
            return _respond(conv.greeting(st))

        sid = m["session_id"]
        try:
            st = conv.load(sid)
            if st.get("awaiting") == "pin":
                need = _pin_len(st)
                # A fresh PIN attempt always starts from an empty buffer.
                st["keypad_buffer"] = ""
                store.put(st)
                if len(digits) != need or not digits.isdigit():
                    prompt = conv.greeting(st).speech if not digits else "यह पिन सही नहीं है। कृपया पूरा पिन फिर से डालिए।"
                    return _twiml(_gather_pin(prompt, need))
                r = None
                for d in digits:
                    r = conv.handle_keypad(sid, d)
                return _respond(r)
            if digits:
                r = conv.handle_keypad(sid, digits[:1])
            elif said:
                if "स्थिति" in said and "समूह" not in said:     # phone ASR hears "किस्त दी" as "स्थिति"
                    said = said.replace("स्थिति", "किस्त")
                conf = f.get("Confidence")
                r = conv.handle_text(sid, said, {"locale": LANG, "confidence": float(conf) if conf else None,
                                                 "channel": "phone"})
            else:
                return _twiml(_gather(NO_INPUT))
        except Exception:                            # never drop the caller on an engine error
            log.exception("phone turn failed")
            return _twiml(_gather("माफ़ कीजिए, फिर से बोलिए।"))
        return _respond(r)
