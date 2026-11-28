"""hermes-pi-lane: run the pi coding agent as a delegated worker under Hermes.

The plugin is deliberately thin at the top. ``register`` wires the tool
surface and nothing else, so an import fault in one tool cannot take the
other one down.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def register(ctx) -> None:
    """Register the pi tools on a Hermes plugin context."""
    from .hermes_pi_lane.tools import register_tools

    register_tools(ctx)
