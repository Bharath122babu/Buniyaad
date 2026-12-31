"""v5 web tools: ``web.search`` (DuckDuckGo HTML by default, keyless) and ``web.fetch`` (through the Reader)."""
from .fetch import check_url, fetch, injection_signals, page_text, read_page
from .search import DuckDuckGoHTML, SearchAdapter, adapter_from_env, parse_results
from .tools import specs

__all__ = ["DuckDuckGoHTML", "SearchAdapter", "adapter_from_env", "check_url", "fetch", "injection_signals",
           "page_text", "parse_results", "read_page", "specs"]
