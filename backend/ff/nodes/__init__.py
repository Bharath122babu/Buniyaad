"""The derivation registry: 13 nodes, D1 to D8 and assets A1 to A5 (design v3, B5)."""
from ..compiler import Graph
from .assets import ASSET_NODES
from .finance import FINANCE_NODES
from .market import MARKET_NODES

ALL_NODES = [*FINANCE_NODES, *MARKET_NODES, *ASSET_NODES]


def default_graph() -> Graph:
    return Graph(ALL_NODES)


def finance_graph() -> Graph:
    """Code-only nodes; used by tests that need no AI client."""
    return Graph(FINANCE_NODES)
