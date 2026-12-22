"""A module imported the first time something is read from it.

For a heavy dependency a module uses in a few functions but names all over
(``pd.DataFrame`` in a return annotation, ``paramiko.SSHException`` in an
``except``): the importing module keeps reading as it did, and a command that
never reaches those functions (``alhazen dashboard`` starting up) does not
pay for the import. Used as::

    if TYPE_CHECKING:
        import pandas as pd
    else:
        pd = lazy_module("pandas")

so a type checker sees the real module.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any


class _LazyModule:
    def __init__(self, name: str) -> None:
        self.__dict__["_name"] = name

    def __getattr__(self, attribute: str) -> Any:
        # Not cached on this object: the real module is in sys.modules after
        # the first read, and an attribute set here (a test's monkeypatch)
        # must stay the only thing that shadows it.
        return getattr(import_module(self.__dict__["_name"]), attribute)

    def __repr__(self) -> str:
        return f"<lazy module {self.__dict__['_name']!r}>"


def lazy_module(name: str) -> Any:
    return _LazyModule(name)
