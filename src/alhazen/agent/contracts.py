"""Static checks of a whole drafted experiment, run before anything is executed or saved.

``check(files, package)`` reads every Python file of an assembled draft and reports, without
importing or running any of it:

- files that do not parse, and literal ``section("...")`` names outside alhazen's closed list;
- ``from <package>.<module> import <name>`` where that module is not in the draft or does
  not define the name (batches written apart drift apart; this is where it shows);
- ``from alhazen... import <name>`` where the installed alhazen has no such name;
- classes that stand in for alhazen devices (``Simulation(tracker=, response=, spikes=)``)
  whose methods cannot be called the way alhazen calls them: missing methods, or methods
  that require arguments the protocol never passes (``poll(self, ctx)`` for ``poll(self)``);
- methods overriding an alhazen base class (a ``Task`` subclass's ``simulation(self)`` for
  ``simulation(self, seed)``) that cannot take the base method's arguments.

Only alhazen's own modules are imported, to read the protocols and signatures; the
generated code is parsed, never imported. A ``Problem`` names the file, the line and what
is wrong in words a model (and a person) can act on.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

MAX_PROBLEMS = 40


@dataclass(frozen=True)
class Problem:
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return (
            f"{self.path}:{self.line}: {self.message}"
            if self.line
            else (f"{self.path}: {self.message}")
        )


# Which alhazen protocol a keyword argument of an alhazen constructor must satisfy. Read from
# alhazen at check time (the protocols' own method signatures), never restated here.
_DEVICE_ARGS: dict[tuple[str, str], tuple[str, str]] = {
    ("Simulation", "tracker"): ("alhazen.devices.eyetracker.protocol", "EyeTracker"),
    ("Simulation", "response"): ("alhazen.devices.response", "ResponseDevice"),
    ("Simulation", "spikes"): ("alhazen.devices.spikes", "SpikeSource"),
}


@dataclass(frozen=True)
class _Arity:
    """What a call can pass (base/protocol side) or what a definition accepts."""

    required: int  # positional parameters without defaults, self excluded
    total: int  # positional parameters, self excluded
    varargs: bool
    kwonly_required: frozenset[str]
    varkw: bool

    def describe(self) -> str:
        if self.required == self.total:
            return f"{self.required} argument{'s' if self.required != 1 else ''}"
        return f"{self.required} to {self.total} arguments"


def _arity_of_function(fn: Any) -> _Arity | None:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return None
    params = list(sig.parameters.values())
    if params and params[0].name in ("self", "cls"):
        params = params[1:]
    pos = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return _Arity(
        required=sum(1 for p in pos if p.default is p.empty),
        total=len(pos),
        varargs=any(p.kind == p.VAR_POSITIONAL for p in params),
        kwonly_required=frozenset(
            p.name for p in params if p.kind == p.KEYWORD_ONLY and p.default is p.empty
        ),
        varkw=any(p.kind == p.VAR_KEYWORD for p in params),
    )


def _arity_of_def(node: ast.FunctionDef | ast.AsyncFunctionDef) -> _Arity:
    a = node.args
    pos = [*a.posonlyargs, *a.args]
    is_static = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in node.decorator_list)
    if pos and not is_static:
        pos = pos[1:]
    defaults = len(a.defaults)
    kw_required = frozenset(
        arg.arg
        for arg, default in zip(a.kwonlyargs, a.kw_defaults, strict=False)
        if default is None
    )
    return _Arity(
        required=max(0, len(pos) - defaults),
        total=len(pos),
        varargs=a.vararg is not None,
        kwonly_required=kw_required,
        varkw=a.kwarg is not None,
    )


def _compatible(called: _Arity, defined: _Arity) -> str | None:
    """Why ``defined`` cannot be called the way ``called`` says, or None."""
    if defined.required > called.required:
        return (
            f"it requires {defined.required} argument{'s' if defined.required != 1 else ''} "
            f"but alhazen passes {called.describe()}"
        )
    if not defined.varargs and defined.total < called.required:
        return f"it takes {defined.describe()} but alhazen passes {called.describe()}"
    extra_kw = defined.kwonly_required - called.kwonly_required
    if extra_kw:
        return "it requires keyword arguments alhazen never passes: " + ", ".join(sorted(extra_kw))
    return None


# ---------------------------------------------------------------- reading the draft
@dataclass
class _Module:
    path: str
    name: str  # dotted module name under src/, or "" outside the package
    tree: ast.Module
    defines: set[str]
    classes: dict[str, ast.ClassDef]
    imported: dict[str, tuple[str, str]]  # local name -> (module, attribute)


def _module_name(path: str) -> str:
    if not path.startswith("src/") or not path.endswith(".py"):
        return ""
    parts = path[4:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _top_names(tree: ast.Module) -> tuple[set[str], dict[str, ast.ClassDef]]:
    names: set[str] = set()
    classes: dict[str, ast.ClassDef] = {}

    def visit(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names.add(node.name)
            elif isinstance(node, ast.ClassDef):
                names.add(node.name)
                classes[node.name] = node
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    names.update(_target_names(target))
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                names.update(_target_names(node.target))
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    names.add((alias.asname or alias.name).split(".")[0])
            elif isinstance(node, (ast.If, ast.Try)):
                visit(node.body)
                visit(getattr(node, "orelse", []))
                for handler in getattr(node, "handlers", []):
                    visit(handler.body)
                visit(getattr(node, "finalbody", []))
            elif isinstance(node, (ast.With, ast.For, ast.While)):
                visit(node.body)

    visit(tree.body)
    return names, classes


def _target_names(target: ast.expr) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        out: set[str] = set()
        for elt in target.elts:
            out |= _target_names(elt)
        return out
    return set()


def _resolve_from(node: ast.ImportFrom, module_name: str, is_package: bool) -> str:
    if not node.level:
        return node.module or ""
    base = module_name.split(".") if module_name else []
    if not is_package:
        base = base[:-1]
    up = node.level - 1
    if up:
        base = base[:-up] if up <= len(base) else []
    return ".".join([*base, *([node.module] if node.module else [])])


def _read(files: Mapping[str, bytes | str]) -> tuple[dict[str, _Module], list[Problem]]:
    from alhazen.config.sections import SECTIONS

    modules: dict[str, _Module] = {}
    problems: list[Problem] = []
    for path in sorted(files):
        if not path.endswith(".py"):
            continue
        raw = files[path]
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError as error:
            problems.append(Problem(path, error.lineno or 0, f"is not valid Python ({error.msg})"))
            continue
        name = _module_name(path)
        defines, classes = _top_names(tree)
        imported: dict[str, tuple[str, str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                source = _resolve_from(node, name, path.endswith("/__init__.py"))
                for alias in node.names:
                    if alias.name != "*":
                        imported[alias.asname or alias.name] = (source, alias.name)
            elif isinstance(node, ast.Call):
                func = node.func
                fname = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                arg = node.args[0] if node.args else None
                if (
                    fname == "section"
                    and isinstance(arg, ast.Constant)
                    and isinstance(arg.value, str)
                    and arg.value not in SECTIONS
                ):
                    problems.append(
                        Problem(
                            path,
                            node.lineno,
                            f"uses parameter section {arg.value!r}; alhazen accepts only "
                            + ", ".join(SECTIONS),
                        )
                    )
        modules[path] = _Module(path, name, tree, defines, classes, imported)
    return modules, problems


# ---------------------------------------------------------------- the checks
def _alhazen_attr(module: str, attr: str) -> tuple[bool, Any]:
    """(module importable, the attribute or a sentinel). Only alhazen is imported."""
    try:
        mod = importlib.import_module(module)
    except Exception:
        return False, None
    if hasattr(mod, attr):
        return True, getattr(mod, attr)
    try:  # a submodule imported by name
        return True, importlib.import_module(f"{module}.{attr}")
    except Exception:
        return True, _MISSING


_MISSING = object()


def _guarded(tree: ast.Module) -> set[int]:
    """ids of imports inside ``try`` blocks that handle an import failure: optional imports
    a file is written to survive without."""
    out: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        caught: set[str] = set()
        for handler in node.handlers:
            if handler.type is None:
                caught.add("Exception")
            for t in handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]:
                if isinstance(t, ast.Name):
                    caught.add(t.id)
        if caught & {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}:
            for stmt in node.body:
                out.update(id(sub) for sub in ast.walk(stmt) if isinstance(sub, ast.ImportFrom))
    return out


def _imports(modules: dict[str, _Module], package: str | None) -> list[Problem]:
    by_name = {m.name: m for m in modules.values() if m.name}
    problems: list[Problem] = []
    for mod in modules.values():
        guarded = _guarded(mod.tree)
        for node in ast.walk(mod.tree):
            if not isinstance(node, ast.ImportFrom) or id(node) in guarded:
                continue
            source = _resolve_from(node, mod.name, mod.path.endswith("/__init__.py"))
            top = source.split(".")[0]
            for alias in node.names:
                if alias.name == "*":
                    continue
                if package and top == package:
                    target = by_name.get(source)
                    if target is None:
                        if f"{source}.{alias.name}" in by_name:
                            continue  # a submodule
                        problems.append(
                            Problem(
                                mod.path,
                                node.lineno,
                                f"imports {alias.name} from {source}, a module the draft "
                                "does not have",
                            )
                        )
                    elif alias.name not in target.defines and (
                        f"{source}.{alias.name}" not in by_name
                    ):
                        problems.append(
                            Problem(
                                mod.path,
                                node.lineno,
                                f"imports {alias.name} from {source}, which does not define "
                                f"it ({target.path} defines: "
                                + ", ".join(
                                    sorted(n for n in target.defines if not n.startswith("_"))[:30]
                                )
                                + ")",
                            )
                        )
                elif top == "alhazen":
                    found, value = _alhazen_attr(source, alias.name)
                    if not found:
                        problems.append(
                            Problem(
                                mod.path,
                                node.lineno,
                                f"imports from {source}, which alhazen does not have",
                            )
                        )
                    elif value is _MISSING:
                        problems.append(
                            Problem(
                                mod.path,
                                node.lineno,
                                f"imports {alias.name} from {source}, "
                                "which alhazen does not define",
                            )
                        )
    return problems


def _methods(cls: ast.ClassDef) -> dict[str, tuple[ast.FunctionDef | ast.AsyncFunctionDef, int]]:
    """Methods a class body defines, aliases (``poll = keys``) included: name -> (def, line)."""
    defs: dict[str, tuple[ast.FunctionDef | ast.AsyncFunctionDef, int]] = {}
    for node in cls.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(isinstance(d, ast.Name) and d.id == "property" for d in node.decorator_list):
                continue
            defs[node.name] = (node, node.lineno)
    for node in cls.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Name)
            and node.value.id in defs
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    defs[target.id] = (defs[node.value.id][0], node.lineno)
    return defs


def _find_class(
    name: str, mod: _Module, modules: dict[str, _Module]
) -> tuple[_Module, ast.ClassDef] | None:
    if name in mod.classes:
        return mod, mod.classes[name]
    source = mod.imported.get(name)
    if source:
        for other in modules.values():
            if other.name == source[0] and source[1] in other.classes:
                return other, other.classes[source[1]]
    return None


def _bases_external(cls: ast.ClassDef, mod: _Module, modules: dict[str, _Module]) -> bool:
    """Whether the class inherits from anything outside the draft (methods may come from it)."""
    for base in cls.bases:
        if isinstance(base, ast.Name):
            if base.id in ("object", "Protocol"):
                continue
            found = _find_class(base.id, mod, modules)
            if found is None:
                return True
            if _bases_external(found[1], found[0], modules):
                return True
        else:
            return True
    return False


def _class_methods(
    cls: ast.ClassDef, mod: _Module, modules: dict[str, _Module], depth: int = 0
) -> dict[str, tuple[ast.FunctionDef | ast.AsyncFunctionDef, int, str]]:
    out: dict[str, tuple[ast.FunctionDef | ast.AsyncFunctionDef, int, str]] = {}
    if depth < 5:
        for base in reversed(cls.bases):
            if isinstance(base, ast.Name):
                found = _find_class(base.id, mod, modules)
                if found:
                    out.update(_class_methods(found[1], found[0], modules, depth + 1))
    for name, (node, line) in _methods(cls).items():
        out[name] = (node, line, mod.path)
    return out


def _protocol_methods(module: str, attr: str) -> dict[str, _Arity]:
    found, proto = _alhazen_attr(module, attr)
    if not found or proto is _MISSING or proto is None:
        return {}
    out: dict[str, _Arity] = {}
    for name, value in vars(proto).items():
        if name.startswith("_") or not inspect.isfunction(value):
            continue
        arity = _arity_of_function(value)
        if arity is not None:
            out[name] = arity
    return out


def _constructed(expr: ast.expr, scope: list[ast.stmt]) -> str | None:
    """The class name an argument expression constructs: ``Cls(...)`` directly, or a name
    assigned ``= Cls(...)`` in the same function."""
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
        return expr.func.id
    if isinstance(expr, ast.Name):
        for node in scope:
            for sub in ast.walk(node):
                if (
                    isinstance(sub, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == expr.id for t in sub.targets)
                    and isinstance(sub.value, ast.Call)
                    and isinstance(sub.value.func, ast.Name)
                ):
                    return sub.value.func.id
    return None


def _devices(modules: dict[str, _Module]) -> list[Problem]:
    problems: list[Problem] = []
    cache: dict[tuple[str, str], dict[str, _Arity]] = {}
    for mod in modules.values():
        for fn in ast.walk(mod.tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
                continue
            body = fn.body
            for call in ast.walk(fn):
                if not isinstance(call, ast.Call):
                    continue
                func = call.func
                cname = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                for kw in call.keywords:
                    target = _DEVICE_ARGS.get((cname, kw.arg or ""))
                    if target is None:
                        continue
                    cls_name = _constructed(kw.value, body)
                    if cls_name is None:
                        continue
                    found = _find_class(cls_name, mod, modules)
                    if found is None:
                        continue  # an alhazen class or something the draft cannot show
                    cmod, cls = found
                    if target not in cache:
                        cache[target] = _protocol_methods(*target)
                    protocol = cache[target]
                    defined = _class_methods(cls, cmod, modules)
                    external = _bases_external(cls, cmod, modules)
                    for meth, called in sorted(protocol.items()):
                        if meth not in defined:
                            if not external:
                                problems.append(
                                    Problem(
                                        cmod.path,
                                        cls.lineno,
                                        f"{cls.name} is passed as Simulation's {kw.arg} but has "
                                        f"no {meth}() ({target[1]} needs "
                                        + ", ".join(f"{m}()" for m in sorted(protocol))
                                        + ")",
                                    )
                                )
                            continue
                        node, line, where = defined[meth]
                        why = _compatible(called, _arity_of_def(node))
                        if why:
                            problems.append(
                                Problem(
                                    where,
                                    line,
                                    f"{cls.name}.{meth}() cannot be called the way alhazen calls "
                                    f"it ({target[1]}.{meth}): {why}",
                                )
                            )
    return problems


def _overrides(modules: dict[str, _Module]) -> list[Problem]:
    """Methods of draft classes that override an alhazen base class's method."""
    problems: list[Problem] = []
    for mod in modules.values():
        for cls in mod.classes.values():
            for base in cls.bases:
                if not isinstance(base, (ast.Name, ast.Attribute)):
                    continue
                if isinstance(base, ast.Name):
                    source = mod.imported.get(base.id)
                else:
                    source = None
                if not source or source[0].split(".")[0] != "alhazen":
                    continue
                found, base_cls = _alhazen_attr(*source)
                if not found or base_cls is _MISSING or not inspect.isclass(base_cls):
                    continue
                for name, (node, line) in _methods(cls).items():
                    if name.startswith("__"):
                        continue
                    original = inspect.getattr_static(base_cls, name, None)
                    if isinstance(original, (staticmethod, classmethod)):
                        continue
                    if not inspect.isfunction(original):
                        continue
                    called = _arity_of_function(original)
                    if called is None:
                        continue
                    why = _compatible(called, _arity_of_def(node))
                    if why:
                        problems.append(
                            Problem(
                                mod.path,
                                line,
                                f"{cls.name}.{name}() overrides {base_cls.__name__}.{name}"
                                f"{inspect.signature(original)} but {why}",
                            )
                        )
    return problems


def check(
    files: Mapping[str, bytes | str],
    package: str | None = None,
    *,
    skip: Collection[str] = (),
) -> list[Problem]:
    """Every static problem of an assembled draft (at most MAX_PROBLEMS), in file order.
    ``package`` is the experiment's own package (``src/<package>/``), if it has one.
    Problems located in the files named by ``skip`` are left out before the limit is
    applied, so they cannot crowd out the others; those files are still read, since the
    others may import them."""
    modules, problems = _read(files)
    if package is None:
        tops = {m.name.split(".")[0] for m in modules.values() if m.name}
        package = next(iter(tops)) if len(tops) == 1 else None
    problems += _imports(modules, package)
    problems += _devices(modules)
    problems += _overrides(modules)
    seen: set[tuple[str, int, str]] = set()
    out: list[Problem] = []
    for p in sorted(problems, key=lambda p: (p.path, p.line, p.message)):
        key = (p.path, p.line, p.message)
        if key not in seen and p.path not in skip:
            seen.add(key)
            out.append(p)
    return out[:MAX_PROBLEMS]


def package_of(files: Mapping[str, Any]) -> str | None:
    """The single package directly under src/, if the draft has exactly one."""
    tops = {p.split("/")[1] for p in files if p.startswith("src/") and p.count("/") >= 2}
    return next(iter(tops)) if len(tops) == 1 else None


__all__ = ["MAX_PROBLEMS", "Problem", "check", "package_of"]
