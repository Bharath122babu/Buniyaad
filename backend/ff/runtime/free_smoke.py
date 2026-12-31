"""One explicitly requested, synthetic, free-only provider check. No agent execution."""
import os
from time import monotonic

from ff.agentsys.ledger import route
from ff.runtime.models import V5OpenAIProvider

MODEL = "kilo:nvidia/nemotron-3.5-lightning:free"


def smoke():
    if not os.getenv("FF_AGENT_LLM_API_KEY"):
        raise SystemExit("Set FF_AGENT_LLM_API_KEY in the process environment.")
    provider = V5OpenAIProvider("http://127.0.0.1:31415/v1", {"small": MODEL}, ("127.0.0.1",),
                                timeout_s=45)
    mark = route.set("free-only")
    start = monotonic()
    try:
        result = provider.complete(
            agent="astra-smoke", tier="small", max_tokens=1024,
            messages=[{"role": "user", "content":
                       "Call inventory.lookup once for SKU TEST73. No other output."}],
            tools=[{"name": "inventory.lookup", "description": "Read synthetic inventory",
                    "input_schema": {"type": "object", "properties": {"sku": {"type": "string"}},
                                     "required": ["sku"]}}])
    finally:
        route.reset(mark)
    calls = result.tool_calls
    passed = (len(calls) == 1 and calls[0].name == "inventory.lookup"
              and calls[0].arguments == {"sku": "TEST73"})
    print(dict(passed=passed, input=result.tokens_in, output=result.tokens_out,
               elapsed_seconds=round(monotonic() - start, 2)))
    return passed


if __name__ == "__main__":
    raise SystemExit(0 if smoke() else 1)
