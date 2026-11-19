"""Figures drawn to a journal's rules.

``theme`` is the one look every alhazen figure shares (sizes, type, line
weights, a colour-blind-safe palette, vector files with editable text); the
figures themselves are built on it. Everything here takes plain data and
imports nothing else from alhazen, so any layer can draw with it.
"""

from alhazen.plotting.theme import PALETTE, context, figure, save

__all__ = ["PALETTE", "context", "figure", "save"]
