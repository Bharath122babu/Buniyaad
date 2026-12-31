"""Conversation turns (design v3, B1 Conversation module, F3 flow 1 and 2).

A turn takes her voice or text, works out what kind of thing she said,
turns an answer or a change into a proposed patch, and reads it back to
her for a yes. Nothing changes until she approves the patch. The next
question always targets the highest-priority missing field, so the
interview never wanders and always ends.
"""
from __future__ import annotations

import re
import secrets
from typing import Any

from . import db, render
from .ai import AIError
from .service import Services
from .state import pointer, schema
from .store import InvalidPatch, StoreError

CONFIDENCE_FLOOR = 0.6

LABELS: dict[str, tuple[str, str]] = {
    "/founder/alias": ("आपका नाम", "Your name"),
    "/idea": ("आपका काम", "Your business"),
    "/founder/location": ("आपकी जगह", "Your place"),
    "/money/savings": ("आपकी बचत", "Your savings"),
    "/money/max_loss": ("ज़्यादा से ज़्यादा जोखिम", "Most you can risk"),
    "/founder/hours_per_day": ("रोज़ के घंटे", "Hours a day"),
    "/products": ("चीज़", "Item"),
    "price": ("क़ीमत", "Price"),
    "inputs": ("सामान का ख़र्चा (एक के लिए)", "Materials (for one)"),
    "prep_minutes": ("बनाने में मिनट", "Minutes to make"),
    "/plan/daily_units": ("रोज़ की बिक्री का लक्ष्य", "Daily sales target"),
    "/plan/open_days_per_month": ("महीने में काम के दिन", "Working days a month"),
    "/money/loan_need": ("लोन", "Loan"),
    "/plan/fixed_costs": ("महीने का पक्का ख़र्चा", "Fixed cost a month"),
    "/plan/one_time_costs": ("शुरू करने का ख़र्चा", "Cost to start"),
}
LOAN = {"none": ("नहीं चाहिए", "not needed"), "small": ("थोड़ा सा", "a small one"), "scheme": ("सरकारी योजना से", "through a scheme")}
TEXT = {
    "confirm": ("सही है?", "Is that right?"),
    "not_understood": ("माफ़ कीजिए, समझ नहीं आया।", "Sorry, I didn't catch that."),
    "question_noted": ("अच्छा सवाल है। पहले योजना पूरी करते हैं।", "Good question. Let's finish the plan first."),
    "done": ("बहुत बढ़िया! अब आपका सामान बना सकते हैं।", "Great! Now I can build your kit."),
    "cannot_skip": ("यह ज़रूरी है, इसे छोड़ नहीं सकते।", "This one is needed; it can't be skipped."),
}

# Labelled guesses for "Skip this" (design v3, F4 Talk table). Shown as estimates everywhere.
SKIP_DEFAULTS: dict[str, Any] = {
    "/founder/hours_per_day": 4.0,
    "/plan/open_days_per_month": 26,
    "/money/loan_need": "none",
    "/plan/one_time_costs/0": {"item": ("शुरू का सामान (अंदाज़ा)", "start-up items (estimate)"), "per": "once"},
    "/plan/fixed_costs/0": {"item": ("महीने का ख़र्चा (अंदाज़ा)", "monthly costs (estimate)"), "per": "month"},
}


def _t(key: str, lang: str) -> str:
    return TEXT[key][0 if lang == "hi" else 1]


def _label(path: str, lang: str) -> str:
    idx = 0 if lang == "hi" else 1
    if path in LABELS:
        return LABELS[path][idx]
    m = re.fullmatch(r"/products/\d+/(price|inputs|prep_minutes)(/.*)?", path)
    if m:
        return LABELS[m.group(1)][idx]
    for key, value in LABELS.items():
        if key.startswith("/") and path.startswith(key):
            return value[idx]
    return path


def _value_text(path: str, value: Any, lang: str) -> str:
    idx = 0 if lang == "hi" else 1
    if isinstance(value, dict) and "value" in value and "source" in value:
        raw = value["value"]
        if any(k in path for k in ("savings", "max_loss", "price", "amount")) or path.endswith(("/inputs/-", "/inputs/0")):
            return render.money(raw, lang)
        return f"{raw:g}" if isinstance(raw, float) else str(raw)
    if path == "/money/loan_need":
        return LOAN.get(value, (value, value))[idx]
    if path == "/idea":
        return value.get("description", "")
    if path == "/founder/location":
        return value.get("district", "")
    if path.startswith("/products") and isinstance(value, dict):
        if "name" in value:
            return value["name"].get(lang) or next(iter(value["name"].values()), "")
        if "amount" in value:
            return render.money(value["amount"]["value"], lang)
    if path.startswith(("/plan/fixed_costs", "/plan/one_time_costs")) and isinstance(value, dict):
        return f"{value['item']} {render.money(value['amount']['value'], lang)}"
    return str(value)


def readback(ops: list[dict[str, Any]], lang: str) -> str:
    """'आपकी बचत: ₹40,000। सही है?' built by code from the ops, never by the LLM."""
    sep = "। " if lang == "hi" else ". "
    parts = [f"{_label(op['path'], lang)}: {_value_text(op['path'], op.get('value'), lang)}"
             for op in ops if op["op"] != "remove"]
    return sep.join(parts) + sep + _t("confirm", lang)


def progress(state: dict[str, Any]) -> float:
    missing = schema.missing_required(state)
    total = len(schema.REQUIRED_PATHS) + max(0, len(state.get("products", [])) - 1) * 3
    return round(max(0.0, 1 - len(missing) / max(total, 1)), 2)


class Conversation:
    def __init__(self, svc: Services):
        self.svc = svc

    def speak(self, text: str, lang: str, business_id: str | None = None, speed: float = 1.0) -> str:
        key = f"tts:{lang}:{speed}:{text}"
        cached = self.svc.blobs.has(key)
        if cached:
            return f"/v1/audio/{cached}"
        audio = self.svc.speech.tts(text, lang, speed)  # type: ignore[arg-type]
        return f"/v1/audio/{self.svc.blobs.put(audio.data, audio.mime, key=key, business_id=business_id)}"

    def _save_turn(self, business_id: str, role: str, text: str, lang: str, **kw: Any) -> str:
        turn_id = f"t_{secrets.token_hex(6)}"
        with self.svc.sessions.begin() as s:
            s.add(db.TurnRow(id=turn_id, business_id=business_id, role=role, text=text, lang=lang, **kw))
        return turn_id

    def history(self, business_id: str, limit: int = 50) -> list[dict[str, Any]]:
        from sqlalchemy import select
        with self.svc.sessions() as s:
            rows = list(s.scalars(select(db.TurnRow).where(db.TurnRow.business_id == business_id)
                                  .order_by(db.TurnRow.created_at.desc()).limit(limit)))
        return [{"turn_id": r.id, "role": r.role, "text": r.text, "lang": r.lang, "patch_id": r.patch_id,
                 "audio_url": f"/v1/audio/{r.audio_blob}" if r.audio_blob else None,
                 "at": r.created_at.isoformat()} for r in reversed(rows)]

    def next_question(self, business_id: str) -> dict[str, Any]:
        version, state = self.svc.store.get_state(business_id)
        lang = state["founder"].get("language", "hi")
        missing = schema.missing_required(state)
        if not missing:
            text = _t("done", lang)
            return {"path": None, "text": text, "audio_url": self.speak(text, lang, business_id),
                    "missing_fields": [], "progress": 1.0, "done": True, "version": version}
        path = missing[0]
        asked = self.svc.ai.interviewer_ask(path, lang, state)
        self._save_turn(business_id, "assistant", asked.question, lang, focus_path=path)
        return {"path": path, "text": asked.question, "example": asked.example,
                "audio_url": self.speak(asked.question, lang, business_id),
                "missing_fields": missing, "progress": progress(state), "done": False, "version": version,
                "skippable": path in SKIP_DEFAULTS}

    def take_turn(self, business_id: str, *, text: str | None = None, audio: bytes | None = None,
                  mime: str = "audio/webm", focus_path: str | None = None, intent: str | None = None,
                  skip: str | None = None) -> dict[str, Any]:
        version, state = self.svc.store.get_state(business_id)
        lang = state["founder"].get("language", "hi")
        base = {"missing_fields": schema.missing_required(state), "progress": progress(state)}

        if skip is not None:
            return self._skip(business_id, version, state, lang, skip, base)

        if text is None:
            heard = self.svc.speech.stt(audio or b"", mime, lang)  # type: ignore[arg-type]
            if heard.confidence < CONFIDENCE_FLOOR or not heard.text:
                msg = _t("not_understood", lang)
                return base | {"turn_id": None, "transcript": heard.text, "intent": None, "understood": False,
                               "reply": {"text": msg, "audio_url": self.speak(msg, lang, business_id)}}
            text = heard.text
        text = text.strip()[:1000]
        turn_id = self._save_turn(business_id, "founder", text, lang, focus_path=focus_path)

        if intent is None:
            try:
                intent = self.svc.ai.router_intent(text, lang).intent
            except AIError:
                intent = "answer"
        if intent == "command":
            cmd = self.svc.ai.router_intent(text, lang).command
            return base | {"turn_id": turn_id, "transcript": text, "intent": "command", "command": cmd,
                           "understood": True, "reply": None}
        if intent == "ledger":
            from .ledger import Ledger
            draft = Ledger(self.svc).draft(business_id, text=text, via="voice" if audio else "keypad")
            return base | {"turn_id": turn_id, "transcript": text, "intent": "ledger", "understood": True,
                           "ledger_draft": draft, "reply": draft["readback"]}
        if intent == "question":
            msg = _t("question_noted", lang)
            return base | {"turn_id": turn_id, "transcript": text, "intent": "question", "understood": True,
                           "reply": {"text": msg, "audio_url": self.speak(msg, lang, business_id)}}

        focus = focus_path if intent == "answer" else None
        if intent == "answer" and focus is None and base["missing_fields"]:
            focus = base["missing_fields"][0]
        try:
            out = self.svc.ai.interviewer_extract(text, lang, focus, state, turn_id, intent=intent)
        except AIError:
            out = None
        ops = [o.model_dump() for o in out.ops] if out and out.understood else []
        ops = [o for o in ops if not any(pointer.is_prefix(p, o["path"]) for p in
                                         ("/derived", "/business_id", "/version", "/schema_version"))]
        if not ops:
            return self._not_understood(business_id, state, lang, turn_id, text, intent, focus, base)
        try:
            patch = self.svc.store.propose(business_id, version, ops, "interviewer", rationale=text, ref=turn_id)
        except (InvalidPatch, StoreError):
            return self._not_understood(business_id, state, lang, turn_id, text, intent, focus, base)
        said = readback(ops, lang)
        audio_url = self.speak(said, lang, business_id)
        self._save_turn(business_id, "assistant", said, lang, patch_id=patch.id)
        return base | {
            "turn_id": turn_id, "transcript": text, "intent": intent, "understood": True, "focus_path": focus,
            "reply": {"text": said, "audio_url": audio_url},
            "proposed_patch": {"patch_id": patch.id, "ops": patch.ops, "warnings": patch.warnings,
                               "readback": {"text": said, "audio_url": audio_url}},
        }

    def _not_understood(self, business_id, state, lang, turn_id, text, intent, focus, base):
        msg = _t("not_understood", lang)
        if focus:
            msg += " " + self.svc.ai.interviewer_ask(focus, lang, state).question
        return base | {"turn_id": turn_id, "transcript": text, "intent": intent, "understood": False,
                       "focus_path": focus, "reply": {"text": msg, "audio_url": self.speak(msg, lang, business_id)}}

    def _skip(self, business_id, version, state, lang, path, base):
        if path not in SKIP_DEFAULTS:
            msg = _t("cannot_skip", lang)
            return base | {"turn_id": None, "transcript": None, "intent": "skip", "understood": False,
                           "reply": {"text": msg, "audio_url": self.speak(msg, lang, business_id)}}
        default = SKIP_DEFAULTS[path]
        if isinstance(default, dict):  # a cost line she skipped: an estimate of zero, marked as a guess
            value = {"item": default["item"][0 if lang == "hi" else 1], "amount": {"value": 0, "source": "guess"},
                     "per": default["per"]}
            path = path.rsplit("/", 1)[0] + "/-"
        else:
            value = default if isinstance(default, str) else {"value": default, "source": "guess"}
        ops = [{"op": "add", "path": path, "value": value}]
        patch = self.svc.store.propose(business_id, version, ops, "interviewer", rationale="skipped")
        said = readback(ops, lang)
        audio_url = self.speak(said, lang, business_id)
        return base | {"turn_id": None, "transcript": None, "intent": "skip", "understood": True, "focus_path": path,
                       "reply": {"text": said, "audio_url": audio_url},
                       "proposed_patch": {"patch_id": patch.id, "ops": patch.ops, "warnings": patch.warnings,
                                          "readback": {"text": said, "audio_url": audio_url}}}
