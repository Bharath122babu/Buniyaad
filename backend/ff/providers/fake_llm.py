"""Offline, deterministic stand-in for a real LLM.

It answers every AI function Founders Factory uses, from the structured
`request.context`, with rules and templates instead of a model. That makes
the full product (intake by voice, assets, checks, ledger) run and test with
no key and no network. Its quality is a floor, not the product: plug in a
real client for natural conversation and writing (README, "Plug in your own
AI client").

Token counts are estimated as characters / 4, so metering and the
rebuild-savings numbers have something to count. They are labelled as
estimates wherever they are shown.
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..ai import parsing
from .llm import LLMRequest, LLMResponse

KNOWN_DISTRICTS = {
    "gwalior": ("Gwalior", "Madhya Pradesh"), "ग्वालियर": ("Gwalior", "Madhya Pradesh"),
    "indore": ("Indore", "Madhya Pradesh"), "इंदौर": ("Indore", "Madhya Pradesh"),
    "bhopal": ("Bhopal", "Madhya Pradesh"), "भोपाल": ("Bhopal", "Madhya Pradesh"),
    "jabalpur": ("Jabalpur", "Madhya Pradesh"), "morena": ("Morena", "Madhya Pradesh"),
    "jaipur": ("Jaipur", "Rajasthan"), "जयपुर": ("Jaipur", "Rajasthan"),
    "lucknow": ("Lucknow", "Uttar Pradesh"), "लखनऊ": ("Lucknow", "Uttar Pradesh"),
    "agra": ("Agra", "Uttar Pradesh"), "आगरा": ("Agra", "Uttar Pradesh"),
    "patna": ("Patna", "Bihar"), "पटना": ("Patna", "Bihar"),
    "nagpur": ("Nagpur", "Maharashtra"), "pune": ("Pune", "Maharashtra"),
    "bengaluru": ("Bengaluru Urban", "Karnataka"), "bangalore": ("Bengaluru Urban", "Karnataka"),
}

CATEGORY_WORDS = [
    ("FOOD_TIFFIN", ("tiffin", "टिफ़िन", "टिफिन", "khana", "खाना", "thali", "थाली", "meal")),
    ("FOOD_SNACKS", ("samosa", "समोसा", "snack", "namkeen", "नमकीन", "pickle", "achar", "अचार", "papad")),
    ("TAILORING", ("silai", "सिलाई", "tailor", "blouse", "ब्लाउज़", "stitch", "kapde")),
    ("BEAUTY", ("parlour", "parlor", "पार्लर", "beauty", "mehndi", "मेहंदी")),
    ("RETAIL_KIRANA", ("kirana", "किराना", "dukaan", "दुकान", "general store")),
    ("HANDICRAFT", ("craft", "handicraft", "मोमबत्ती", "candle", "embroidery", "कढ़ाई")),
]

PRODUCT_WORDS = {
    "thali": ("thali", "थाली", "Meal plate", "plate"), "थाली": ("thali", "थाली", "Meal plate", "plate"),
    "tiffin": ("tiffin", "टिफ़िन", "Tiffin", "box"), "टिफ़िन": ("tiffin", "टिफ़िन", "Tiffin", "box"),
    "samosa": ("samosa", "समोसा", "Samosa", "piece"), "समोसा": ("samosa", "समोसा", "Samosa", "piece"),
    "chai": ("chai", "चाय", "Tea", "cup"), "चाय": ("chai", "चाय", "Tea", "cup"),
    "blouse": ("blouse", "ब्लाउज़", "Blouse", "piece"), "ब्लाउज़": ("blouse", "ब्लाउज़", "Blouse", "piece"),
    "achar": ("achar", "अचार", "Pickle", "jar"), "अचार": ("achar", "अचार", "Pickle", "jar"),
}

QUESTIONS = {
    "/founder/alias": ("आपका नाम क्या है? मैं आपको किस नाम से बुलाऊँ?", "What is your name? What should I call you?"),
    "/idea": ("आप कौन सा काम शुरू करना चाहते हैं?", "What business do you want to start?"),
    "/founder/location": ("आप किस शहर या ज़िले में हैं?", "Which town or district are you in?"),
    "/money/savings": ("शुरू करने के लिए आपके पास कितनी बचत है?", "How much savings do you have to start with?"),
    "/founder/hours_per_day": ("आप रोज़ कितने घंटे इस काम को दे सकते हैं?", "How many hours a day can you give this?"),
    "/products/0": ("आप सबसे पहले क्या बेचेंगे?", "What will you sell first?"),
    "price": ("एक {name} कितने रुपये में बेचेंगे?", "How much will you sell one {name} for?"),
    "inputs": ("एक {name} बनाने में सामान का कितना ख़र्चा आता है?", "How much do the materials for one {name} cost?"),
    "prep": ("एक {name} बनाने में कितने मिनट लगते हैं?", "How many minutes does one {name} take to make?"),
    "/plan/daily_units": ("रोज़ कितने {name} बेचने की सोच रहे हैं?", "How many {name} do you plan to sell each day?"),
    "/plan/open_days_per_month": ("महीने में कितने दिन काम करेंगे?", "How many days a month will you work?"),
    "/plan/one_time_costs/0": ("शुरू करने के लिए क्या-क्या ख़रीदना होगा? सब मिलाकर कितने रुपये लगेंगे?",
                               "What do you need to buy to start? How much will it all cost?"),
    "/plan/fixed_costs/0": ("हर महीने कोई पक्का ख़र्चा है, जैसे गैस या किराया? महीने में कितना?",
                            "Is there a fixed cost every month, like gas or rent? How much a month?"),
    "/money/loan_need": ("क्या आपको लोन चाहिए? नहीं, थोड़ा सा, या सरकारी योजना से?",
                         "Do you need a loan? No, a small one, or through a government scheme?"),
}


def _sourced(value: Any, turn_id: str | None) -> dict[str, Any]:
    out = {"value": value, "source": "founder_said"}
    if turn_id:
        out["ref"] = turn_id
    return out


class FakeLLM:
    def complete(self, request: LLMRequest) -> LLMResponse:
        ctx = request.context
        fn = request.function
        if fn == "interviewer.extract":
            out = self._extract(ctx)
        elif fn == "interviewer.ask":
            out = self._ask(ctx)
        elif fn == "router.intent":
            out = self._intent(ctx["utterance"])
        elif fn == "builder.catalog":
            out = self._catalog(ctx)
        elif fn.startswith("builder."):
            out = self._asset(ctx)
        elif fn == "checker.judge":
            out = {"claims": []}  # the templates below make no market claims
        elif fn == "ledger.extract_voice":
            out = self._ledger(ctx.get("transcript", ""), ctx.get("products", []))
        elif fn == "ledger.extract_photo":
            text = ""
            if request.images:
                try:
                    text = request.images[0].decode("utf-8")
                except UnicodeDecodeError:
                    text = ""
            out = self._ledger(text, ctx.get("products", []))
        elif fn == "translate":
            out = {"text": ctx["text"]}  # offline: no translation; callers label it
        else:
            raise ValueError(f"FakeLLM does not know {fn}")
        text = json.dumps(out, ensure_ascii=False)
        prompt_chars = sum(len(m.content) for m in request.messages)
        return LLMResponse(text=text, input_tokens=prompt_chars // 4, output_tokens=len(text) // 4,
                           model="fake-offline")

    # ---- interviewer ---------------------------------------------------------

    def _ask(self, ctx: dict[str, Any]) -> dict[str, Any]:
        path, lang = ctx["path"], ctx["lang"]
        idx = 0 if lang == "hi" else 1
        m = re.fullmatch(r"/products/(\d+)(/\w+)?(/.*)?", path)
        if path in QUESTIONS:
            q = QUESTIONS[path][idx]
        elif m and m.group(2):
            key = {"/price": "price", "/inputs": "inputs", "/prep_minutes": "prep"}.get(m.group(2), "price")
            q = QUESTIONS[key][idx]
        else:
            q = QUESTIONS["/products/0"][idx]
        return {"question": q.format(name=_product_name(ctx.get("state", {}), m, lang)), "example": None}

    def _intent(self, utterance: str) -> dict[str, Any]:
        low = utterance.lower().strip()
        commands = {"hisaab": ("hisaab", "हिसाब"), "badlo": ("badlo", "बदलो"), "suno": ("suno", "सुनो", "सुनाओ"),
                    "wapas": ("wapas", "वापस", "back")}
        for cmd, words in commands.items():
            if low in words:
                return {"intent": "command", "command": cmd}
        if parsing.has_any(low, ("becha", "बेचा", "biki", "बिकी", "बिके", "sold", "aaj ", "आज ")):
            return {"intent": "ledger", "command": None}
        if parsing.has_any(low, ("ab ", "अब ", "badal", "बदल", "nahi ", "now ", "changed", "instead")):
            return {"intent": "change", "command": None}
        if low.endswith("?") or parsing.has_any(low, ("kya ", "क्या ", "kaise", "कैसे", "what", "how")):
            return {"intent": "question", "command": None}
        return {"intent": "answer", "command": None}

    def _extract(self, ctx: dict[str, Any]) -> dict[str, Any]:
        text: str = ctx["utterance"]
        focus: str | None = ctx.get("focus_path")
        state: dict[str, Any] = ctx.get("state") or {}
        turn = ctx.get("turn_id")
        lang = ctx.get("lang", "hi")
        if ctx.get("intent") == "change" or focus is None:
            return self._change(text, state, turn)
        ops = self._answer(focus, text, state, turn, lang)
        return {"understood": bool(ops), "ops": ops, "quote": text if ops else None}

    def _answer(self, focus: str, text: str, state: dict[str, Any], turn: str | None, lang: str) -> list[dict]:
        n = parsing.first_number(text)
        if focus == "/founder/alias":
            name = re.sub(r"^(mera naam|my name is|मेरा नाम|naam|i am|main)\s+", "", text.strip(), flags=re.I)
            name = re.sub(r"\s+(hai|है|hoon|हूँ)\.?$", "", name).strip(" .।")
            return [{"op": "add", "path": "/founder/alias", "value": name[:60]}] if name else []
        if focus == "/idea":
            category = next((c for c, words in CATEGORY_WORDS if parsing.has_any(text, words)), "OTHER")
            mode = "home"
            if parsing.has_any(text, ("stall", "ठेला", "thela", "rehdi")):
                mode = "stall"
            elif parsing.has_any(text, ("shop", "dukaan", "दुकान")) and category != "RETAIL_KIRANA":
                mode = "shop"
            elif parsing.has_any(text, ("online", "ऑनलाइन")):
                mode = "online"
            return [{"op": "add", "path": "/idea", "value": {"category": category, "description": text[:500], "mode": mode}}]
        if focus == "/founder/location":
            low = text.lower()
            hit = next((v for k, v in KNOWN_DISTRICTS.items() if k in low), None)
            if not hit:
                return []
            return [{"op": "add", "path": "/founder/location",
                     "value": {"district": hit[0], "state": hit[1], "area_type": "urban"}}]
        if focus in ("/money/savings", "/money/max_loss"):
            paise = parsing.rupees_to_paise(text)
            return [] if paise is None else [{"op": "add", "path": focus, "value": _sourced(paise, turn)}]
        if focus == "/founder/hours_per_day":
            return [] if n is None or not 0.5 <= n <= 16 else [
                {"op": "add", "path": focus, "value": _sourced(float(n), turn)}]
        if focus == "/products/0":
            low = text.lower()
            pid, hi, en, unit = next((v for k, v in PRODUCT_WORDS.items() if k in low),
                                     (parsing.slug(text, "item1"), text[:40], text[:40], "piece"))
            return [{"op": "add", "path": "/products/-",
                     "value": {"id": pid, "name": {"hi": hi, "en": en}, "unit": unit, "inputs": []}}]
        m = re.fullmatch(r"/products/(\d+)/(price|inputs/0|prep_minutes)", focus)
        if m:
            i, field = m.group(1), m.group(2)
            if field == "price":
                paise = parsing.rupees_to_paise(text)
                return [] if paise is None else [{"op": "add", "path": f"/products/{i}/price", "value": _sourced(paise, turn)}]
            if field == "inputs/0":
                paise = parsing.rupees_to_paise(text)
                return [] if paise is None else [{"op": "add", "path": f"/products/{i}/inputs/-", "value": {
                    "item": "सामान" if lang == "hi" else "materials", "amount": _sourced(paise, turn), "per": "unit"}}]
            return [] if n is None else [{"op": "add", "path": f"/products/{i}/prep_minutes", "value": _sourced(int(n), turn)}]
        if focus == "/plan/daily_units":
            products = state.get("products") or []
            if not products or n is None:
                return []
            return [{"op": "add", "path": f"/plan/daily_units/{products[0]['id']}", "value": _sourced(int(n), turn)}]
        if focus == "/plan/open_days_per_month":
            return [] if n is None or not 1 <= n <= 31 else [{"op": "add", "path": focus, "value": _sourced(int(n), turn)}]
        if focus in ("/plan/one_time_costs/0", "/plan/fixed_costs/0"):
            once = focus.startswith("/plan/one_time")
            paise = parsing.rupees_to_paise(text)
            nothing = parsing.has_any(text, ("kuch nahi", "कुछ नहीं", "nothing", "none", "koi nahi", "कोई नहीं", "nahi", "नहीं"))
            if paise is None and not nothing:
                return []
            item = ("शुरू का सामान" if once else "महीने का ख़र्चा") if lang == "hi" else ("start-up items" if once else "monthly costs")
            if parsing.has_any(text, ("kiraya", "किराया", "rent")):
                item = "किराया" if lang == "hi" else "rent"
            elif parsing.has_any(text, ("gas", "गैस", "cylinder", "सिलेंडर")):
                item = "गैस" if lang == "hi" else "gas"
            return [{"op": "add", "path": focus.rsplit("/", 1)[0] + "/-", "value": {
                "item": item, "amount": _sourced(paise or 0, turn), "per": "once" if once else "month"}}]
        if focus == "/money/loan_need":
            if parsing.has_any(text, ("yojana", "योजना", "scheme", "sarkari", "सरकारी")):
                need = "scheme"
            elif parsing.has_any(text, ("thoda", "थोड़ा", "small", "chhota", "छोटा")):
                need = "small"
            elif parsing.has_any(text, ("nahi", "नहीं", "no", "na ")) or text.strip().lower() in ("na", "no"):
                need = "none"
            else:
                return []
            return [{"op": "add", "path": focus, "value": need}]
        return []

    def _change(self, text: str, state: dict[str, Any], turn: str | None) -> dict[str, Any]:
        paise = parsing.rupees_to_paise(text)
        n = parsing.first_number(text)
        ops: list[dict[str, Any]] = []
        products = state.get("products") or []
        if parsing.has_any(text, ("bachat", "बचत", "savings", "paas", "पास", "hazaar", "हज़ार", "हजार")) and paise is not None \
                and not parsing.has_any(text, ("daam", "दाम", "price", "kimat", "क़ीमत", "कीमत")):
            ops.append({"op": "replace", "path": "/money/savings", "value": _sourced(paise, turn)})
        elif parsing.has_any(text, ("daam", "दाम", "price", "kimat", "क़ीमत", "कीमत")) and paise is not None and products:
            ops.append({"op": "replace", "path": "/products/0/price", "value": _sourced(paise, turn)})
        elif parsing.has_any(text, ("roz", "रोज़", "रोज", "daily", "per day")) and n is not None and products:
            ops.append({"op": "replace", "path": f"/plan/daily_units/{products[0]['id']}", "value": _sourced(int(n), turn)})
        elif parsing.has_any(text, ("ghante", "घंटे", "hours")) and n is not None:
            ops.append({"op": "replace", "path": "/founder/hours_per_day", "value": _sourced(float(n), turn)})
        elif parsing.has_any(text, ("kiraya", "किराया", "rent")) and paise is not None:
            ops.append({"op": "add", "path": "/plan/fixed_costs/-", "value": {
                "item": "किराया" if "किराया" in text else "rent", "amount": _sourced(paise, turn), "per": "month"}})
        return {"understood": bool(ops), "ops": ops, "quote": text if ops else None}

    # ---- builder ---------------------------------------------------------------

    def _asset(self, ctx: dict[str, Any]) -> dict[str, Any]:
        asset, lang = ctx["asset"], ctx["lang"]
        have = set(ctx.get("placeholders", []))
        unit = ctx.get("inputs", {}).get("unit_name", "")

        class Placeholders:
            # `{ph[name]}` in a template becomes `{{name}}` when that placeholder exists, else "".
            def __getitem__(self, name: str) -> str:
                return "{{" + name + "}}" if name in have else "—"

        ph = Placeholders()

        t = _TEMPLATES[asset][lang]
        # With no fixed monthly costs, "sell at least 0 a day" would read oddly; say it plainly.
        variant = _NO_FIXED.get(asset, {}).get(lang, {}) if ctx.get("inputs", {}).get("no_fixed_costs") else {}
        sections = []
        for key in ctx.get("required_sections", []):
            heading, body = t["sections"][key]
            body = variant.get(key, body)
            sections.append({"heading": heading, "body": body.format(ph=ph, unit=unit).strip()})
        headline = variant.get("headline", t["headline"])
        return {"title": t["title"], "headline": headline.format(ph=ph, unit=unit), "sections": sections}

    def _catalog(self, ctx: dict[str, Any]) -> dict[str, Any]:
        lang = ctx["lang"]
        items, lines = [], []
        for p in ctx["products"]:
            name = p["name"].get(lang) or next(iter(p["name"].values()))
            desc = f"घर का बना ताज़ा {name}" if lang == "hi" else f"Fresh home-made {name.lower()}"
            items.append({"product_id": p["id"], "description": desc})
            lines.append(f"• {name}: {{{{price_{p['id']}}}}}")
        head = "नमस्ते! घर का बना खाना अब मिलेगा:" if lang == "hi" else "Hello! Home-made food, now available:"
        tail = "ऑर्डर के लिए इसी नंबर पर मैसेज करें।" if lang == "hi" else "Message this number to order."
        return {"items": items, "whatsapp_text": "\n".join([head, *lines, tail])}

    # ---- ledger -------------------------------------------------------------------

    def _ledger(self, text: str, products: list[dict[str, Any]]) -> dict[str, Any]:
        low = text.lower()
        units: dict[str, int] = {}
        confidence: dict[str, float] = {}
        for p in products:
            names = {p["id"].lower(), *(n.lower() for n in p.get("name", {}).values())}
            for name in names:
                m = re.search(r"(\S+)\s+" + re.escape(name), low)
                if m:
                    n = parsing.first_number(m.group(1))
                    if n is not None:
                        units[p["id"]] = int(n)
                        confidence[f"units.{p['id']}"] = 0.9
                        break
        sales = None
        m = re.search(r"(₹\s*[\d,]+|[\d,]+\s*(?:rupaye|rupees|रुपये|रुपए|rs))", low)
        if m:
            sales = parsing.rupees_to_paise(m.group(1))
            confidence["sales_paise"] = 0.9
        expenses = None
        m = re.search(r"(?:kharcha|ख़र्चा|खर्चा|expense[s]?)\D{0,10}([\d,]+)", low)
        if m:
            expenses = parsing.rupees_to_paise(m.group(1))
            confidence["expenses_paise"] = 0.8
        date = None
        if parsing.has_any(low, ("kal", "कल", "yesterday")):
            date = "yesterday"
        return {"date": date, "units": units, "sales_paise": sales, "expenses_paise": expenses, "confidence": confidence}


def _product_name(state: dict[str, Any], m: re.Match | None, lang: str) -> str:
    products = state.get("products") or []
    i = int(m.group(1)) if m else 0
    if i < len(products):
        names = products[i].get("name", {})
        return names.get(lang) or next(iter(names.values()), "")
    if products:
        names = products[0].get("name", {})
        return names.get(lang) or next(iter(names.values()), "")
    return "चीज़" if lang == "hi" else "item"


_TEMPLATES: dict[str, dict[str, dict[str, Any]]] = {
    "plan_30_day": {
        "hi": {
            "title": "पहले महीने की योजना",
            "headline": "रोज़ कम से कम {ph[breakeven_units]} {unit} बेचने से ख़र्चे निकल आएँगे।",
            "sections": {
                "week1": ("पहला हफ़्ता: तैयारी", "सामान ख़रीदें। शुरू करने का कुल ख़र्चा {ph[startup_total]} है। पड़ोस और जान-पहचान वालों को बताएँ।"),
                "week2": ("दूसरा हफ़्ता: पहले ग्राहक", "रोज़ {ph[planned_units]} {unit} का लक्ष्य रखें। हर शाम हिसाब लिखें।"),
                "week3": ("तीसरा हफ़्ता: सुधार", "देखें कौन सी चीज़ ज़्यादा बिकी। ग्राहकों से राय पूछें।"),
                "week4": ("चौथा हफ़्ता: हिसाब", "महीने का अनुमानित मुनाफ़ा {ph[monthly_profit]} है। असली बिक्री से मिलाएँ।"),
                "daily": ("रोज़ का समय", "रोज़ लगभग {ph[minutes_needed]} मिनट लगेंगे, आपके पास {ph[minutes_available]} मिनट हैं।"),
            },
        },
        "en": {
            "title": "Your first-month plan",
            "headline": "Selling at least {ph[breakeven_units]} {unit} a day covers your costs.",
            "sections": {
                "week1": ("First week: get ready", "Buy what you need. Starting costs come to {ph[startup_total]}. Tell neighbours and friends."),
                "week2": ("Second week: first customers", "Aim for {ph[planned_units]} {unit} a day. Write down sales every evening."),
                "week3": ("Third week: improve", "See what sold best. Ask customers what they liked."),
                "week4": ("Fourth week: check the numbers", "Planned profit for the month is {ph[monthly_profit]}. Compare it with real sales."),
                "daily": ("Daily time", "This takes about {ph[minutes_needed]} minutes a day; you have {ph[minutes_available]}."),
            },
        },
    },
    "loan_report": {
        "hi": {
            "title": "काम की रिपोर्ट (लोन के लिए मसौदा)",
            "headline": "शुरू करने के लिए कुल {ph[startup_total]} चाहिए।",
            "sections": {
                "about": ("काम के बारे में", "यह घर से चलने वाला छोटा काम है। योजना उद्यमी के अपने बताए आँकड़ों पर बनी है।"),
                "money_needed": ("कितना पैसा चाहिए", "शुरू करने का ख़र्चा {ph[startup_total]} है। अपनी बचत {ph[savings]} है। कमी {ph[startup_gap]} है।"),
                "monthly_plan": ("महीने का हिसाब", "अनुमानित बिक्री {ph[monthly_revenue]}, कुल ख़र्चा {ph[monthly_costs]}, मुनाफ़ा {ph[monthly_profit]}।"),
                "schemes": ("सरकारी योजनाएँ", "मिलती-जुलती योजनाएँ नीचे दी गई सूची में हैं। आवेदन से पहले सरकारी दफ़्तर से पुष्टि करें।"),
                "risks": ("जोखिम", "बिक्री अनुमान से कम हो सकती है। ये अनुमान हैं, पक्के नतीजे नहीं।"),
            },
        },
        "en": {
            "title": "Business report (draft for a loan)",
            "headline": "Starting needs {ph[startup_total]} in total.",
            "sections": {
                "about": ("About the business", "A small home-based business. The plan uses the founder's own figures."),
                "money_needed": ("Money needed", "Starting costs are {ph[startup_total]}. Own savings are {ph[savings]}. The gap is {ph[startup_gap]}."),
                "monthly_plan": ("Monthly plan", "Planned sales {ph[monthly_revenue]}, total costs {ph[monthly_costs]}, profit {ph[monthly_profit]}."),
                "schemes": ("Government schemes", "Matching schemes are listed below. Confirm with the official office before applying."),
                "risks": ("Risks", "Sales may be lower than planned. These are estimates, not promised results."),
            },
        },
    },
    "voice_summary": {
        "hi": {
            "title": "सुनने के लिए सार",
            "headline": "आपकी योजना का सार।",
            "sections": {
                "summary": ("सार", "शुरू करने का ख़र्चा {ph[startup_total]}। महीने का अनुमानित मुनाफ़ा {ph[monthly_profit]}। ख़र्चे निकालने के लिए रोज़ कम से कम {ph[breakeven_units]} {unit} बेचने हैं।"),
            },
        },
        "en": {
            "title": "Summary to listen to",
            "headline": "Your plan in short.",
            "sections": {
                "summary": ("Summary", "Starting costs {ph[startup_total]}. Planned monthly profit {ph[monthly_profit]}. To cover costs, sell at least {ph[breakeven_units]} {unit} a day."),
            },
        },
    },
}


_NO_FIXED: dict[str, dict[str, dict[str, str]]] = {
    "plan_30_day": {
        "hi": {"headline": "महीने का कोई पक्का ख़र्चा नहीं है, इसलिए हर बिकी {unit} पर कमाई है।"},
        "en": {"headline": "You have no fixed monthly costs, so every {unit} you sell earns money."},
    },
    "voice_summary": {
        "hi": {"summary": "शुरू करने का ख़र्चा {ph[startup_total]}। महीने का अनुमानित मुनाफ़ा {ph[monthly_profit]}। महीने का कोई पक्का ख़र्चा नहीं है।"},
        "en": {"summary": "Starting costs {ph[startup_total]}. Planned monthly profit {ph[monthly_profit]}. You have no fixed monthly costs."},
    },
}
