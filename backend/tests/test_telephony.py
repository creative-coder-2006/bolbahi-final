"""Simulated Twilio voice calls (form-encoded webhooks, exactly as Twilio posts them)."""
from fastapi.testclient import TestClient


def _post(c, path, **form):
    r = c.post(path, data=form)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml"), r.text
    return r.text


def test_bookkeeper_phone_call_end_to_end(monkeypatch):
    monkeypatch.setenv("WARM_PROMPTS", "off")
    from app import main, telephony
    from app.engine.ledger import Ledger
    with TestClient(main.app) as c:
        call = "CA" + "1" * 32
        x = _post(c, "/api/twilio/voice", CallSid=call, From="+919876543210")
        assert "बहीखाता या समूह प्रमुख के लिए 1" in x and 'input="dtmf"' in x
        x = _post(c, "/api/twilio/turn", CallSid=call, Digits="1")                 # bookkeeper
        assert "पाँच अंकों का पिन" in x and "दुर्गा" not in x
        assert 'input="dtmf" numDigits="5"' in x                                    # whole PIN in one Gather
        x = _post(c, "/api/twilio/turn", CallSid=call, Digits="135")                # real-call failure: lost keys
        assert "पूरा पिन" in x and 'numDigits="5"' in x and "दुर्गा" not in x
        x = _post(c, "/api/twilio/turn", CallSid=call)                             # timeout, nothing pressed
        assert "पाँच अंकों का पिन" in x
        x = _post(c, "/api/twilio/turn", CallSid=call, Digits="12399")              # wrong PIN
        assert "पिन सही नहीं" in x and 'numDigits="5"' in x
        x = _post(c, "/api/twilio/turn", CallSid=call, Digits="12345")
        assert "दुर्गा महिला समूह" in x and 'language="hi-IN"' in x and 'input="dtmf speech"' in x
        x = _post(c, "/api/twilio/turn", CallSid=call, SpeechResult="बैठक शुरू करो, सुनीता आज नहीं आई", Confidence="0.9")
        assert "अनुपस्थित: सुनीता" in x
        _post(c, "/api/twilio/turn", CallSid=call, Digits="1")
        x = _post(c, "/api/twilio/turn", CallSid=call, SpeechResult="रेखा ने 100 रुपये बचत जमा किए", Confidence="0.88")
        assert "रेखा" in x and "हाँ के लिए एक" in x
        x = _post(c, "/api/twilio/turn", CallSid=call, Digits="1")
        assert "दर्ज कर लिया" in x
        x = _post(c, "/api/twilio/turn", CallSid=call)                             # silence
        assert "सुन रही" in x
        savings = [t for t in Ledger(main.STORE, telephony.PHONE_GROUP).txns() if t["type"] == "SAVING"]
        assert [t["amount_paise"] for t in savings] == [10000]
        sess = c.get(f"/api/calls?group_id={telephony.PHONE_GROUP}").json()
        assert sess                                                                 # the dashboard sees the call


def test_member_phone_call_and_goodbye(monkeypatch):
    monkeypatch.setenv("WARM_PROMPTS", "off")
    from app import main
    with TestClient(main.app) as c:
        call = "CA" + "2" * 32
        _post(c, "/api/twilio/voice", CallSid=call, From="+919800000000")
        x = _post(c, "/api/twilio/turn", CallSid=call, Digits="2")
        assert "पिन" in x
        assert 'numDigits="4"' in x
        x = _post(c, "/api/twilio/turn", CallSid=call, Digits="1005")
        assert "लक्ष्मी" in x
        x = _post(c, "/api/twilio/turn", CallSid=call, SpeechResult="मेरी बचत कितनी है", Confidence="0.9")
        assert "बचत" in x and "₹" not in x                                          # spoken words, not symbols
        x = _post(c, "/api/twilio/turn", CallSid=call, SpeechResult="धन्यवाद", Confidence="0.9")
        assert "<Hangup/>" in x


def test_role_menu_repeats_on_bad_key(monkeypatch):
    monkeypatch.setenv("WARM_PROMPTS", "off")
    from app import main
    with TestClient(main.app) as c:
        call = "CA" + "3" * 32
        _post(c, "/api/twilio/voice", CallSid=call)
        x = _post(c, "/api/twilio/turn", CallSid=call, Digits="9")
        assert "1 दबाइए" in x
        x = _post(c, "/api/twilio/turn", CallSid="CAunknown", Digits="1")          # unknown call -> menu
        assert "1 दबाइए" in x


def test_everyone_came_phrasings_from_a_real_call():
    """Real call: 'सब लोग आ गए हैं।' was not understood, then Twilio heard 'कब आए हैं?'. Both must work."""
    from app.conversation import Conversation
    from app.seed import seed
    from app.store.base import MemoryStore
    for said in ["सब लोग आ गए हैं।", "कब आए हैं?", "सब आ गए", "सभी हाज़िर हैं", "sab log aa gaye", "everyone came"]:
        s = MemoryStore(); seed(s); c = Conversation(s)
        st, _ = c.create("meeting", "hi-IN")
        for k in "12345":
            c.handle_keypad(st["session_id"], k)
        c.handle_text(st["session_id"], "बैठक शुरू करो")
        r = c.handle_text(st["session_id"], said)
        assert r.state == "AWAITING_CONFIRMATION" and "5 में से 5" in r.display, (said, r.display)
        r = c.handle_keypad(st["session_id"], "1")
        assert r.state == "COMMITTED", said
    # names still win: an absentee is never swallowed by the "everyone" rule
    s = MemoryStore(); seed(s); c = Conversation(s)
    st, _ = c.create("meeting", "hi-IN")
    for k in "12345":
        c.handle_keypad(st["session_id"], k)
    c.handle_text(st["session_id"], "बैठक शुरू करो")
    r = c.handle_text(st["session_id"], "सब आ गए, बस सुनीता नहीं आई")
    assert "5 में से 4" in r.display and "सुनीता" in r.display
