"""The browser device: an injected page indexer, a page-state format, a policy layer, one actor per
profile and the ``browser.*`` tools.

    from ff.devices.browser import BrowserActor, DomainPolicy, PlaywrightBackend, specs
    actor = BrowserActor(PlaywrightBackend(profile_dir=Path("~/.ff/browser/default")),
                         domains=DomainPolicy(allow=("*.gov.in",))).start()
    tools = specs(actor)
"""
from .actor import BrowserActor
from .backend import BackendEvent, BrowserBackend, BrowserError, TabInfo, Target
from .node_backend import NodeBackend
from .playwright_backend import PlaywrightBackend
from .policy import DomainPolicy, MappingSecretStore, SecretStore
from .state import format_state, format_tabs
from .tools import specs

__all__ = ["BackendEvent", "BrowserActor", "BrowserBackend", "BrowserError", "DomainPolicy", "MappingSecretStore",
           "NodeBackend", "PlaywrightBackend", "SecretStore", "TabInfo", "Target", "format_state", "format_tabs",
           "specs"]
