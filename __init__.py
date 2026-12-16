"""Compatibility shim for legacy ``import __init__`` consumers.

Historically this file was a full 1,900-line copy of the agent engine. It
drifted from ``modules.engine.agent_runtime`` (stale limits and defaults),
so attribute access is now delegated lazily to the single runtime module
(PEP 562). The package itself stays a normal package: ``sys.modules`` is
never replaced, unlike the ``__main__`` entry-point shims in ``agent.py``.
"""

from __future__ import annotations


def __getattr__(name: str):
    from modules.engine import agent_runtime

    return getattr(agent_runtime, name)


def __dir__():
    from modules.engine import agent_runtime

    return sorted(set(globals()) | set(dir(agent_runtime)))
