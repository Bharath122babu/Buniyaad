"""Use the desktop's consented ChatGPT session for public office drafts only."""

import http.client
import json

from ..agentsys.providers import ChatResult, estimate_tokens
from ..runtime.models import ModelError


class ChatGPTDrafts:
    name = "ChatGPT plan"

    def __init__(self, port, secret):
        self.port = int(port)
        self.secret = secret

    def complete(self, *, messages, tools, tier, max_tokens, agent):
        if tools or [m["role"] for m in messages] != ["system", "user"]:
            raise ModelError("ChatGPT plan access is limited to public drafts.")
        body = json.dumps({
            "instructions": messages[0]["content"],
            "input": messages[1]["content"],
        }).encode()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=65)
        try:
            conn.request("POST", "/draft", body, {
                "Authorization": "Bearer " + self.secret,
                "Content-Type": "application/json",
            })
            response = conn.getresponse()
            if response.status == 401:
                raise ModelError("Reconnect ChatGPT and allow plan usage.")
            if response.status == 429:
                raise ModelError("Check your ChatGPT plan limits in Manage usage.")
            if response.status != 200:
                raise ModelError("ChatGPT could not complete the draft.")
            text = json.loads(response.read(16384))["text"]
            if not isinstance(text, str) or not text.strip():
                raise ModelError("Empty ChatGPT draft.")
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            raise ModelError("The desktop ChatGPT connection is unavailable.") from None
        finally:
            conn.close()
        # The DevKit returns completed text only. These estimates are for local task budgets.
        return ChatResult(content=text, tokens_in=estimate_tokens(body.decode()),
                          tokens_out=estimate_tokens(text))
