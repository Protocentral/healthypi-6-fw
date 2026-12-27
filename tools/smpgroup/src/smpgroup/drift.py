# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""Check a spec against the Zephyr firmware that implements it.

A host-side protocol definition is a transcription of what the firmware does,
and transcriptions rot. This module re-derives the facts from the C sources and
reports where the spec disagrees: command ids, which commands are actually
routed and for which operations, the error-code table, and whether every
declared CBOR key appears in *that command's* handler.

Keys are scoped per command: the dispatch table names each op's handler
function, and a key must appear in that function, in a function it calls within
the given sources, or at file scope in its file (a static key table). A
global search would pass a key that only a *different* command emits -- which is
how a phantom ``off`` in one reply survived because another reply has one. When
a handler cannot be located the check falls back to the global search, so it is
never weaker than that.

It parses rather than compiles, so it is a heuristic: macros that build key
strings, or handlers outside the given sources, fall back as above.

Stdlib only. Point it at a Zephyr tree with :class:`Sources` and run
:func:`check`; wire the result into pytest or CI.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .spec import Field, Group, Op, Status


@dataclass(frozen=True, slots=True)
class Sources:
    """Where the firmware's truth lives.

    ``header``    -- declares ``<id_prefix><NAME> = 0x…`` (or a decimal id) and
                     the error enum
    ``dispatch``  -- the handler table, entries like ``[<id_prefix><NAME>] = {…}``
                     with ``.mh_read =``/``.mh_write =`` or a positional
                     ``{ read_fn, write_fn }``
    ``handlers``  -- the .c files that encode/decode CBOR keys

    One file may be all three: see :meth:`single_file`.
    """

    header: Path
    dispatch: Path
    handlers: tuple[Path, ...]
    id_prefix: str
    #: empty for a group that defines no error codes of its own
    err_prefix: str = ""
    #: name of the C enum holding the group's error codes
    err_enum: str | None = None

    @classmethod
    def zephyr(
        cls,
        directory: str | Path,
        *,
        id_prefix: str,
        err_prefix: str = "",
        header: str | None = None,
        dispatch: str | None = None,
        err_enum: str | None = None,
    ) -> "Sources":
        """Convention: one directory with a header, a dispatch .c, and handlers."""
        d = Path(directory)
        hdrs = sorted(d.glob("*.h"))
        srcs = sorted(d.glob("*.c"))
        hdr = d / header if header else (hdrs[0] if hdrs else d / "missing.h")
        dsp = d / dispatch if dispatch else Path(str(hdr).replace(".h", ".c"))
        return cls(
            header=hdr,
            dispatch=dsp,
            handlers=tuple(p for p in srcs if p != dsp),
            id_prefix=id_prefix,
            err_prefix=err_prefix,
            err_enum=err_enum,
        )

    @classmethod
    def single_file(
        cls,
        path: str | Path,
        *,
        id_prefix: str,
        err_prefix: str = "",
        err_enum: str | None = None,
    ) -> "Sources":
        """A group whose ids, dispatch table and handlers are in one .c file."""
        p = Path(path)
        return cls(p, p, (p,), id_prefix, err_prefix, err_enum)

    def exists(self) -> bool:
        return self.header.is_file() and self.dispatch.is_file()


@dataclass(slots=True)
class Report:
    """What the firmware says, and where the spec disagrees with it."""

    declared: dict[str, int] = field(default_factory=dict)
    routed: set[str] = field(default_factory=set)
    errors: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def __str__(self) -> str:
        if self.ok:
            return (
                f"spec matches firmware: {len(self.declared)} ids declared, "
                f"{len(self.routed)} routed, {len(self.errors)} error codes"
            )
        return "spec/firmware drift:\n" + "\n".join(f"  - {p}" for p in self.problems)


def _c_int(text: str) -> int:
    """A C integer literal: hex, octal (leading 0) or decimal."""
    if text[:2].lower() == "0x":
        return int(text, 16)
    return int(text, 8 if len(text) > 1 and text[0] == "0" else 10)


def _declared_ids(src: Sources) -> dict[str, int]:
    text = _strip_comments(src.header.read_text())
    pat = re.compile(
        r"\b" + re.escape(src.id_prefix) + r"([A-Z0-9_]+)\s*=\s*(0[xX][0-9A-Fa-f]+|\d+)"
    )
    return {m.group(1).lower(): _c_int(m.group(2)) for m in pat.finditer(text)}


def _routed(src: Sources) -> set[str]:
    text = _strip_comments(src.dispatch.read_text())
    pat = re.compile(r"\[" + re.escape(src.id_prefix) + r"([A-Z0-9_]+)\]\s*=")
    return {m.group(1).lower() for m in pat.finditer(text)}


def _error_codes(src: Sources) -> dict[str, int]:
    if not src.err_prefix:
        return {}
    text = src.header.read_text()
    if src.err_enum and src.err_enum in text:
        text = text[text.index(src.err_enum) :]
        if "}" in text:
            text = text[: text.index("}")]
    pat = re.compile(re.escape(src.err_prefix) + r"([A-Z0-9_]+)\s*=\s*(\d+)")
    return {m.group(1): int(m.group(2)) for m in pat.finditer(text)}


def _handler_text(src: Sources) -> str:
    return "\n".join(_strip_comments(p.read_text()) for p in src.handlers if p.is_file())


_C_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
# A function definition: a name, a parameter list, then an opening brace
# (possibly on the next line). Declarations end in ';' and do not match.
_FUNC_DEF = re.compile(r"^[A-Za-z_][\w \t\*]*?\b([A-Za-z_]\w*)\s*\([^;{}]*\)\s*\{", re.M)
_CONTROL = {"if", "for", "while", "switch", "return", "sizeof", "do", "else"}


def _strip_comments(text: str) -> str:
    return _C_COMMENT.sub(" ", text)


def _functions(src: Sources) -> tuple[dict[str, str], dict[str, str]]:
    """Map each function defined in the sources to its body, and to the
    file-scope text of the file that defines it (everything outside functions:
    static tables, macros)."""
    bodies: dict[str, str] = {}
    scope: dict[str, str] = {}
    for path in (*src.handlers, src.dispatch):
        if not path.is_file():
            continue
        text = _strip_comments(path.read_text())
        outside: list[str] = []
        pos = 0
        found: list[tuple[str, int, int]] = []
        for m in _FUNC_DEF.finditer(text):
            if m.start() < pos or m.group(1) in _CONTROL:
                continue
            depth, i = 0, m.end() - 1
            while i < len(text):
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            found.append((m.group(1), m.start(), i + 1))
            outside.append(text[pos : m.start()])
            pos = i + 1
        outside.append(text[pos:])
        file_scope = "\n".join(outside)
        for name, start, end in found:
            bodies[name] = text[start:end]
            scope[name] = file_scope
    return bodies, scope


def _op_handlers(src: Sources) -> dict[tuple[str, Op], str]:
    """``(command, op) -> handler function`` from the dispatch table.

    Entries come in both C initialiser styles: designated
    (``.mh_read = fn``) and positional (``{ read_fn, write_fn }``, the order of
    ``struct mgmt_handler``).
    """
    text = _strip_comments(src.dispatch.read_text())
    entry = re.compile(r"\[" + re.escape(src.id_prefix) + r"([A-Z0-9_]+)\]\s*=\s*\{([^}]*)\}")
    out: dict[tuple[str, Op], str] = {}
    for m in entry.finditer(text):
        body = m.group(2)
        positional = [] if "." in body else [p.strip() for p in body.split(",")]
        for i, (op, slot) in enumerate(((Op.READ, "mh_read"), (Op.WRITE, "mh_write"))):
            if positional:
                name = positional[i] if i < len(positional) else ""
            else:
                fn = re.search(r"\." + slot + r"\s*=\s*([A-Za-z_]\w*)", body)
                name = fn.group(1) if fn else ""
            if re.fullmatch(r"[A-Za-z_]\w*", name) and name != "NULL":
                out[(m.group(1).lower(), op)] = name
    return out


def _reachable_text(fn: str, bodies: dict[str, str], scope: dict[str, str]) -> str | None:
    """The handler's body, every function it calls that the sources define
    (transitively), and the file-scope text of each. None if ``fn`` is not
    defined in the sources."""
    if fn not in bodies:
        return None
    seen: set[str] = set()
    todo = [fn]
    parts: list[str] = []
    while todo:
        name = todo.pop()
        if name in seen or name not in bodies:
            continue
        seen.add(name)
        parts.append(bodies[name])
        parts.append(scope[name])
        for call in re.findall(r"\b([A-Za-z_]\w*)\s*\(", bodies[name]):
            if call in bodies and call not in seen:
                todo.append(call)
    return "\n".join(parts)


def _all_fields(fields: tuple[Field, ...]) -> list[Field]:
    out: list[Field] = []
    for f in fields:
        out.append(f)
        out.extend(_all_fields(f.nested))
    return out


def check(group: Group, src: Sources, *, check_keys: bool = True) -> Report:
    """Compare ``group`` against the firmware in ``src``."""
    rep = Report()
    if not src.exists():
        rep.problems.append(f"firmware sources not found at {src.header.parent}")
        return rep

    rep.declared = _declared_ids(src)
    rep.routed = _routed(src)
    rep.errors = _error_codes(src)
    handlers = _handler_text(src) if check_keys else ""
    op_fn = _op_handlers(src)
    if check_keys:
        bodies, scope = _functions(src)

    for cmd in group.commands:
        fw_id = rep.declared.get(cmd.name)
        if fw_id is None:
            rep.problems.append(f"{cmd.name}: in the spec, not declared by the firmware")
            continue
        if fw_id != cmd.cmd_id:
            rep.problems.append(
                f"{cmd.name}: spec id {cmd.cmd_id:#06x} != firmware {fw_id:#06x}"
            )
        is_routed = cmd.status is not Status.UNREACHABLE
        if (cmd.name in rep.routed) != is_routed:
            rep.problems.append(
                f"{cmd.name}: spec says {cmd.status.value}, firmware "
                f"{'routes' if cmd.name in rep.routed else 'does not route'} it"
            )
        # Only where the table was understood: a macro entry names no handler.
        fw_ops = {op for op in Op if (cmd.name, op) in op_fn}
        if is_routed and fw_ops and fw_ops != set(cmd.ops):
            rep.problems.append(
                f"{cmd.name}: spec says {'/'.join(o.value for o in cmd.ops)}, firmware "
                f"handles {'/'.join(o.value for o in Op if o in fw_ops)}"
            )
        if check_keys and cmd.status is Status.LIVE:
            for op in cmd.ops:
                fn = op_fn.get((cmd.name, op))
                text = _reachable_text(fn, bodies, scope) if fn else None
                where = f"its {op.value} handler {fn}()" if text is not None else "any handler"
                if text is None:
                    text = handlers
                seen: set[str] = set()
                for group_fields in cmd.schema(op):
                    for f in _all_fields(group_fields):
                        if f.name in seen:
                            continue
                        seen.add(f.name)
                        if f'"{f.name}"' not in text:
                            rep.problems.append(
                                f"{cmd.name}: key {f.name!r} does not appear in {where}"
                            )

    spec_ids = {c.name for c in group.commands}
    for name, cid in sorted(rep.declared.items(), key=lambda kv: kv[1]):
        if name not in spec_ids:
            rep.problems.append(
                f"{name} ({cid:#06x}): declared by the firmware, missing from the spec"
            )
    for name in sorted(rep.routed - spec_ids):
        rep.problems.append(f"{name}: routed by the firmware, missing from the spec")

    for code, (name, _hint) in sorted(group.errors.items()):
        if name not in rep.errors:
            rep.problems.append(f"error {name} ({code}): not in the firmware enum")
        elif rep.errors[name] != code:
            rep.problems.append(
                f"error {name}: spec {code} != firmware {rep.errors[name]}"
            )
    spec_err = {n for n, _ in group.errors.values()}
    for name, code in sorted(rep.errors.items(), key=lambda kv: kv[1]):
        if name not in spec_err:
            rep.problems.append(f"error {name} ({code}): in the firmware, not the spec")

    return rep
