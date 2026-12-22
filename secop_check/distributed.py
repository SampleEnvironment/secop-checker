# *****************************************************************************
# Copyright (c) 2024-2025 by the authors, see LICENSE
#
# This program is free software; you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation; either version 2 of the License, or (at your option) any later
# version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT
# ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE.  See the GNU General Public License for more
# details.
#
# You should have received a copy of the GNU General Public License along with
# this program; if not, write to the Free Software Foundation, Inc.,
# 59 Temple Place, Suite 330, Boston, MA  02111-1307  USA
#
# Module authors:
#   Alexander Zaft <a.zaft@fz-juelich.de>
#   Georg Brandl <g.brandl@fz-juelich.de>
#
# *****************************************************************************

"""Checks systems that are spread over several SEC nodes (draft RFC-110).

Each node declares the part of a system it provides, up to a *root*: a system
that is not a subsystem of another one on that node.  Roots with the same name
on several nodes are one system, and are merged from there down by role name.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from enum import Enum
from typing import Any

from rich.panel import Panel
from rich.text import Text

from . import DiagnosticBase, Severity
from . import context as ctx
from .checker import Checker
from .dataty import Dataty
from .schema import System
from .visitors import system_parts


class Status(Enum):
    # the parts contradict each other, or one violates its schema
    INVALID = 'invalid'
    # the parts fit together, but a schema is not known
    UNVERIFIED = 'unverified'
    # valid, but required roles are missing
    INCOMPLETE = 'incomplete'
    COMPLETE = 'complete'


_STATUS_COLORS = {
    Status.INVALID: 'red',
    Status.UNVERIFIED: 'yellow',
    Status.INCOMPLETE: 'yellow',
    Status.COMPLETE: 'green',
}


@dataclass
class AssembledSystem:
    """A root system, assembled from all nodes that declare it."""

    name: str
    system: str
    status: Status
    # equipment ids of the nodes
    nodes: list[str]
    # paths of the missing required roles, e.g. "hotel1.slot1.pressure"
    missing: list[str] = field(default_factory=list)


class _Node:
    """The systems of one node, and what its own check found about them."""

    def __init__(self, name: str, desc: dict[str, Any],
                 checker: Checker) -> None:
        self.name = name
        self.inv = checker.get_inv()
        self.modules = _dict(desc.get('modules'))
        self.systems = {
            key: entry for key, entry in _dict(desc.get('systems')).items()
            if isinstance(entry, dict)}
        self.roots = self._find_roots()

        self.invalid: set[str] = set()
        for diag in checker.get_diags():
            if diag.step == 'systems' and diag.severity >= Severity.ERROR:
                self.invalid |= {item.name for item in diag.ctx.path
                                 if isinstance(item, ctx.System)}

    def _subsystems(self, key: str) -> set[str]:
        return {target for target in system_parts(self.systems[key]).values()
                if target not in self.modules and target in self.systems}

    def _find_roots(self) -> list[str]:
        contained = {target for key in self.systems
                     for target in self._subsystems(key)}
        roots = [key for key in self.systems if key not in contained]
        # systems that only contain each other have no root; one of them
        # stands in for it, so that they are not lost
        reached: set[str] = set()
        for key in [*roots, *self.systems]:
            if key in reached:
                continue
            if key not in roots:
                roots.append(key)
            todo = {key}
            while todo:
                reached |= todo
                todo = {t for k in todo for t in self._subsystems(k)} - reached
        return roots

    def reference(self, key: str) -> tuple[str, str]:
        """Name and version (or '') of the schema of a system."""
        name, _, version = str(self.systems[key].get('system')).partition(':')
        return name, version

    def definition(self, key: str) -> System | None:
        name, version = self.reference(key)
        if version and not version.isdigit():
            return None
        return self.inv.get(System, name, int(version) if version else None)


class DistributedChecker(DiagnosticBase):
    """Checks several node descriptions, and their systems as a whole."""

    def __init__(self, additional: list[str], output: str, *,
                 missing_roles: Severity | None = Severity.WARNING) -> None:
        """Create a checker for a set of nodes.

        `missing_roles` is the severity to report required roles with that
        none of the nodes provides, None not to report them.
        """
        super().__init__(output)
        self._additional = additional
        self._missing_roles = missing_roles
        self._systems: list[AssembledSystem] = []

    def get_systems(self) -> list[AssembledSystem]:
        """Return the outcome for each root system, sorted by name."""
        return self._systems

    def check(self, nodes: list[tuple[str, str, str]]) -> None:
        """Check `(source, version, description)` of each node.

        The source, e.g. the file name, names a node without equipment id.
        """
        parts: dict[str, _Node] = {}
        for source, version, text in nodes:
            node = self._check_node(source, version, text, set(parts))
            if node is not None:
                parts[node.name] = node

        self._step = 'distributed'
        by_root: dict[str, list[_Node]] = {}
        for node in parts.values():
            for root in node.roots:
                by_root.setdefault(root, []).append(node)

        for root, members in sorted(by_root.items()):
            self._systems.append(self._assemble(root, members, set(by_root)))

    def _check_node(self, source: str, version: str, text: str,
                    known: set[str]) -> _Node | None:
        # invalid JSON is reported by the checker
        try:
            desc = _dict(json.loads(text.removeprefix('describing . ')))
        except json.JSONDecodeError:
            desc = {}
        name = str(desc.get('equipment_id') or source)
        if name in known:
            with self.with_context(ctx.SECNode(name)):
                self.emit(Severity.WARNING,
                          f'{source} has the equipment_id of another node '
                          'and is left out')
            return None

        # what is missing is decided over all nodes
        checker = Checker(version, self._additional, self._output,
                          missing_roles=None, node_name=name)
        try:
            checker.check(text)
        finally:
            self._diags += checker.get_diags()
        return _Node(name, desc, checker)

    def _assemble(self, root: str, nodes: list[_Node],
                  roots: set[str]) -> AssembledSystem:
        merge = _Merge()
        for other in sorted(roots - {root}):
            if other.lower() == root.lower():
                merge.problem(root, f'differs only in case from {other!r}')
        merge.merge(root, [(node, root, (root,)) for node in nodes])

        for path, msg in merge.problems:
            with self.with_context(ctx.System(path)):
                self.emit(Severity.ERROR, msg)
        if self._missing_roles is not None:
            for path in merge.missing:
                parent, _, role = path.rpartition('.')
                with self.with_context(ctx.System(parent)):
                    self.emit(self._missing_roles,
                              f'no node provides the required role {role!r}')

        if merge.problems or merge.invalid:
            status = Status.INVALID
        elif merge.unverified:
            status = Status.UNVERIFIED
        elif merge.missing:
            status = Status.INCOMPLETE
        else:
            status = Status.COMPLETE
        return AssembledSystem(root, nodes[0].reference(root)[0], status,
                               [node.name for node in nodes], merge.missing)

    def print_systems(self) -> None:
        """Print the outcome for each root system."""
        if self._output == 'json':
            for system in self._systems:
                entry = asdict(system) | {'status': system.status.value}
                self._out.write(json.dumps({'assembled': entry}) + '\n')
        elif self._output == 'text' and self._systems:
            content = Text()
            for i, system in enumerate(self._systems):
                content.append('\n' if i else '')
                content.append(system.status.value,
                               style=_STATUS_COLORS[system.status])
                content.append(f'  {system.name} ({system.system}) on '
                               f"{', '.join(system.nodes)}")
            self._richconsole.print(Panel(content, title=' Systems '))


# a node, the name of a system there, and the systems it was reached through
_Source = tuple[_Node, str, tuple[str, ...]]


class _Merge:
    """Merges the parts of one root system, and collects what is wrong."""

    def __init__(self) -> None:
        self.problems: list[tuple[str, str]] = []
        self.missing: list[str] = []
        # a node's own check found an error in one of the parts
        self.invalid = False
        self.unverified = False

    def problem(self, path: str, msg: str) -> None:
        self.problems.append((path, msg))

    def merge(self, path: str, sources: list[_Source]) -> None:
        """Merge the system at `path` and the subsystems below it."""
        definition = self._definition(path, sources)
        if definition is None:
            self.unverified = True
        # an unknown schema is an error on the node, but not a contradiction
        self.invalid |= any(key in node.invalid and node.definition(key)
                            for node, key, _ in sources)

        roles: dict[str, list[_Source]] = {}
        for node, key, seen in sources:
            for role, target in system_parts(node.systems[key]).items():
                roles.setdefault(role, []).append((node, target, seen))

        spellings: dict[str, str] = {}
        for role in roles:
            other = spellings.setdefault(role.lower(), role)
            if other != role:
                self.problem(path, f'roles {other!r} and {role!r} differ '
                             'only in case')

        for role, targets in roles.items():
            self._merge_role(path, role, targets)

        if definition is not None:
            self.missing += [f'{path}.{role}' for role in _required(definition)
                             if role not in roles]

    def _merge_role(self, path: str, role: str,
                    targets: list[_Source]) -> None:
        modules = [t for t in targets if t[1] in t[0].modules]
        systems = [t for t in targets if t[1] not in t[0].modules
                   and t[1] in t[0].systems]
        for node, target, _ in targets:
            if target not in node.modules and target not in node.systems:
                self.problem(path, f'{role!r} maps to {target!r}, which does '
                             f'not exist on {node.name}')

        if modules and systems:
            self.problem(path, f'{role!r} is a module on {modules[0][0].name} '
                         f'and a system on {systems[0][0].name}')
            return
        if len(modules) > 1:
            providers = ' and '.join(f'{node.name} ({target})'
                                     for node, target, _ in modules)
            self.problem(path, f'{role!r} is provided by {providers}')

        # reported by the check of the node
        looping = [t for t in systems if t[1] in t[2]]
        self.invalid |= bool(looping)
        if systems and not looping:
            self.merge(f'{path}.{role}', [(node, target, (*seen, target))
                                          for node, target, seen in systems])

    def _definition(self, path: str, sources: list[_Source]) -> System | None:
        """Return the schema of a system, which its parts have to agree on."""
        first, first_key, _ = sources[0]
        name, version = first.reference(first_key)
        found: tuple[_Node, System] | None = None
        for node, key, _ in sources:
            other_name, other_version = node.reference(key)
            if other_name != name or \
               (version and other_version and version != other_version):
                self.problem(
                    path, f"is a {first.systems[first_key].get('system')!r} "
                    f"on {first.name} and a "
                    f"{node.systems[key].get('system')!r} on {node.name}")
                continue
            definition = node.definition(key)
            if definition is None:
                continue
            if found is None:
                found = node, definition
            elif _signature(definition) != _signature(found[1]):
                self.problem(path, f'the definitions of {name!r} that '
                             f'{found[0].name} and {node.name} link differ')
        return found[1] if found else None


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _required(system: System) -> list[str]:
    """Return the required roles of a system, those of its bases first."""
    optional: dict[str, bool] = {}

    def collect(system: System) -> None:
        for base in system.bases:
            collect(base)
        for role, part in {**system.modules, **system.systems}.items():
            optional[role] = getattr(part, 'optional', False)

    collect(system)
    return [role for role in optional if not optional[role]]


def _signature(system: System) -> object:
    """Return what a definition requires, to compare it with another one.

    Subsystems count by name: they are compared where they are merged.
    """
    return (
        system.name, system.version,
        [_signature(base) for base in system.bases],
        {role: (_plain(iface), getattr(iface, 'optional', False))
         for role, iface in system.modules.items()},
        {role: (part.name, part.version, getattr(part, 'optional', False))
         for role, part in system.systems.items()},
    )


def _plain(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in fields(value)
                if f.name not in ('description', 'link')}
    if isinstance(value, Dataty):
        return type(value).__name__, _plain(vars(value))
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()
                if key != 'description'}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value
