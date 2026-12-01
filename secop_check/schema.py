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

from __future__ import annotations

import threading
import time
from copy import deepcopy
from dataclasses import dataclass
from io import StringIO
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, TypeVar, cast
from urllib.parse import urlparse, urlunparse

if TYPE_CHECKING:
    # keep 3.9 compatibility (after that, from types import EllipsisType)
    import enum
    from importlib.abc import Traversable
    class EllipsisType(enum.Enum):
        Ellipsis = ...
    Ellipsis = EllipsisType.Ellipsis  # noqa: A001

import requests
import yaml

from . import DiagnosticBase, Severity
from .context import File, Generic
from .dataty import Dataty

COMMON_META = {'kind', 'name', 'version', 'description'}

# (connect, read) timeouts in seconds for fetching remote schema files
REMOTE_TIMEOUT = (30, 60)
# seconds a fetched remote schema file is reused without fetching it again
REMOTE_CACHE_TTL = 600.0

_session = requests.Session()
_clock = time.monotonic  # replaceable in tests
# uri -> (fetch time, text); only successful fetches are stored
_remote_cache: dict[str, tuple[float, str]] = {}
_remote_locks: dict[str, threading.Lock] = {}
_remote_locks_guard = threading.Lock()


def clear_remote_cache() -> None:
    """Forget all cached remote schema files."""
    with _remote_locks_guard:
        _remote_cache.clear()


def _fetch_remote(uri: str) -> str:
    """Fetch a remote file, reusing a cached copy that is fresh enough.

    Concurrent requests for the same URI share a single fetch.  If fetching
    fails and an older copy is cached, that copy is used instead.
    """
    with _remote_locks_guard:
        lock = _remote_locks.setdefault(uri, threading.Lock())
    with lock:
        cached = _remote_cache.get(uri)
        if cached and _clock() - cached[0] < REMOTE_CACHE_TTL:
            return cached[1]
        try:
            resp = _session.get(uri, timeout=REMOTE_TIMEOUT)
            resp.raise_for_status()
        except requests.RequestException:
            if cached:
                return cached[1]
            raise
        _remote_cache[uri] = (_clock(), resp.text)
        return resp.text


def is_retryable(err: BaseException) -> bool:
    """Whether fetching the same remote file again may succeed.

    True for timeouts, connection errors, 408, 429 and server errors; false
    for anything else, e.g. a 404 or a file that is not valid YAML.
    """
    if isinstance(err, (requests.Timeout, requests.ConnectionError)):
        return True
    if isinstance(err, requests.HTTPError) and err.response is not None:
        status = err.response.status_code
        return status in (408, 429) or status >= 500  # noqa: PLR2004
    return False


def requests_open(uri: str) -> StringIO:
    """Open a URI using requests and return a file-like object."""
    return StringIO(_fetch_remote(uri))


@dataclass
class Entity:
    name: str
    version: int
    link: str | None
    description: str

SomeEntity = TypeVar('SomeEntity', bound=Entity)
V = TypeVar('V')


@dataclass
class Property(Entity):
    dataty: Dataty
    optional: bool
    forced_value: Any | None


@dataclass
class Dataprop:  # not an Entity!
    dataty: Dataty
    optional: bool
    default: Any


@dataclass
class Datainfo(Entity):
    dataty: Dataty
    dataprops: dict[str, Dataprop]


@dataclass
class Parameter(Entity):
    datainfo: dict[str, Any]
    readonly: bool
    optional: bool
    properties: list[Property]

    @staticmethod
    def from_postfix(name: str, postfix: ParameterPostfix) -> Parameter:
        return Parameter(
            name=name,
            version=postfix.version,
            link=postfix.link,
            description=postfix.description,
            datainfo=postfix.datainfo,
            readonly=postfix.readonly,
            optional=True,
            properties=postfix.properties,
        )


@dataclass
class ParameterPostfix(Entity):
    datainfo: dict[str, Any]
    readonly: bool
    properties: list[Property]


@dataclass
class Command(Entity):
    argument: dict[str, Any]
    result: dict[str, Any]
    optional: bool
    properties: list[Property]


@dataclass
class Interface(Entity):
    base: Interface | None
    parameters: list[Parameter]
    commands: list[Command]
    properties: list[Property]


@dataclass
class Feature(Entity):
    parameters: list[Parameter]
    commands: list[Command]
    properties: list[Property]


@dataclass
class System(Entity):
    bases: list[System]
    modules: dict[str, Interface]
    systems: dict[str, System]


@dataclass
class Properties:
    node: list[Property]
    system: list[Property]
    module: list[Property]
    parameter: list[Property]
    command: list[Property]


@dataclass
class Repository(Entity):
    files: list[str]
    systems: list[System]
    interfaces: list[Interface]
    features: list[Feature]
    parameters: list[Parameter]
    postfixes: list[ParameterPostfix]
    commands: list[Command]
    properties: Properties
    datainfo: list[Datainfo]


# "fake" entites for global_props

@dataclass
class Module(Entity):
    pass


@dataclass
class SECNode(Entity):
    pass


class Inventory:
    def __init__(self) -> None:
        self._all_objects: dict[type[Entity], dict[str, list]] = {}
        self._global: dict[type[Entity], set] = {}
        self._global_props: dict[type[Entity], set] = {}

    def add(self, obj: Entity) -> None:
        self._all_objects.setdefault(
            obj.__class__, {}).setdefault(obj.name, []).append(obj)

    def add_global(self, kind: type[Entity], name: str) -> None:
        self._global.setdefault(kind, set()).add(name)

    def add_global_props(self, kind: type[Entity], name: str) -> None:
        self._global_props.setdefault(kind, set()).add(name)

    def get(self, kind: type[SomeEntity], name: str,
            version: int | None = None) -> SomeEntity | None:
        if kind not in self._all_objects:
            return None
        if name not in self._all_objects[kind]:
            return None
        if version is not None:
            for obj in self._all_objects[kind][name]:
                if obj.version == version:
                    return obj
            return None
        return self._all_objects[kind][name][0]

    def get_all(self, kind: type[SomeEntity]) -> dict[str, list[SomeEntity]]:
        return self._all_objects.get(kind, {})

    def is_global(self, kind: type[Entity], name: str) -> bool:
        return name in self._global.get(kind, {})

    def get_global(self, kind: type[SomeEntity]) -> list[SomeEntity]:
        # TODO: multiple versions
        return [self._all_objects[kind][name][0] for
                name in self._global.get(kind, {})]

    def get_global_props(self, kind: type[SomeEntity]) -> list[Property]:
        # TODO: multiple versions
        return [self._all_objects[Property][name][0] for
                name in self._global_props.get(kind, {})]


class Loader(DiagnosticBase):
    def __init__(self, root: Traversable | Path, output: str) -> None:
        super().__init__(output)
        self._inv = Inventory()
        self._root = root

    def _load_one(self, uri: str, raw_objects: dict) -> None:
        try:
            openfunc = requests_open if '://' in uri else open
            with openfunc(uri) as f:
                data = list(yaml.safe_load_all(f))
        except Exception as err:  # noqa: BLE001
            raise self.emit_catastrophic(
                f'could not load repository YAML from {uri}: {err}',
                retryable=is_retryable(err)) from None

        with self.with_context(File(uri)):
            for spec in data:
                if not isinstance(spec, dict):
                    self.emit(Severity.ERROR,
                              'expected a YAML mapping, got '
                              f'{type(spec).__name__}')
                    continue
                ok = True
                for req in COMMON_META:
                    if req not in spec:
                        self.emit(Severity.ERROR, 'found yaml item without '
                                  f'required {req}: {spec!r}')
                        ok = False
                if not ok:
                    continue
                spec['description'] = spec['description'].strip()
                raw_objects.setdefault(
                    spec['kind'], {}).setdefault(
                        spec['name'], {})[spec['version']] = spec

    def load_repo(self, uri: str) -> Repository:
        raw_objects: dict = {}
        self._load_one(uri, raw_objects)

        repos = raw_objects.get('Repository', {})
        if len(repos) != 1:
            raise self.emit_catastrophic('did not find exactly one '
                                         f'schema repository in {uri}')
        repos = next(iter(repos.values()))
        if len(repos) != 1:
            raise self.emit_catastrophic('did not find exactly one '
                                         f'schema repository in {uri}')
        repo = next(iter(repos.values()))

        for filename in repo.get('files', []):
            if '://' in uri:
                parsed = urlparse(uri)
                new_path = str(PurePosixPath(parsed.path).parent / filename)
                new_uri = urlunparse(parsed._replace(path=new_path))
            else:
                new_uri = Path(uri).parent / filename
            self._load_one(str(new_uri), raw_objects)

        # this will also resolve all reachable subobjects and add them to
        # the inventory
        return cast('Repository', Converter(self, raw_objects).convert(repo))

    def load(self, version: str, additional: list[str]) -> None:
        ver_root = self._root.joinpath(f'version-{version}.yaml')
        if not ver_root.is_file():
            raise self.emit_catastrophic(
                f'no root yaml found for version {version}')
        with self.with_context(Generic('Loading', f'version-{version}.yaml')):
            self.load_repo(str(ver_root))

        for add in additional:
            with self.with_context(Generic('Loading', add)):
                self.load_repo(add)

    def get_inv(self) -> Inventory:
        return self._inv


desc_dict = dict[str, Any]


class Converter:
    def __init__(self, loader: Loader, raw: dict) -> None:
        self.loader = loader
        self.inv = loader.get_inv()
        self.raw = raw

    def convert(self, data: desc_dict) -> Entity:
        try:
            method = getattr(self, '_mk_' + data['kind'].lower())
        except AttributeError:
            raise self.loader.emit_catastrophic(
                f'unknown yaml kind {data["kind"]} in object {data["name"]!r}') \
                from None
        with self.loader.with_context(Generic(data['kind'], data['name'])):
            return method(data)

    def _resolve(self, kind: type[SomeEntity], reference: object) -> SomeEntity:
        kind_name = kind.__name__
        if isinstance(reference, dict):
            reference = cast('desc_dict', reference)
            if not reference:
                raise self.loader.emit_catastrophic(
                    f'empty {kind_name} reference')
            name, props = reference.popitem()
            if reference:
                reference[name] = props
                raise self.loader.emit_catastrophic(
                    f'invalid reference {reference}, needs to be '
                    'a 1-element dictionary')
            if not isinstance(props, dict):
                raise self.loader.emit_catastrophic(
                    f'invalid {kind_name} inline definition for {name!r}: '
                    f'expected a mapping, got {type(props).__name__}')
            if 'definition' not in props:
                if 'description' not in props:
                    if 'parameters' not in props and 'commands' not in props:
                        self.loader.emit(Severity.ERROR,
                                         'spec item must have a description')
                    props['description'] = ''
                props['kind'] = kind_name
                props['version'] = 0
                props['name'] = name
                return cast('SomeEntity', self.convert(props))
            base = deepcopy(self._resolve(kind, props.pop('definition')))
            for key, val in props.items():
                setattr(base, key, val)  # TODO: does not resolve!
            return base

        if not isinstance(reference, str):
            raise self.loader.emit_catastrophic(
                f'invalid {kind_name} reference type {reference!r}')

        if ':' not in reference:
            raise self.loader.emit_catastrophic(
                f'invalid {kind_name} reference {reference!r}')
        name, version_str = reference.split(':')
        try:
            version = int(version_str)
        except ValueError:
            self.loader.emit(Severity.ERROR, f'invalid version {version_str}')
            version = 0

        if done := self.inv.get(kind, name, version):
            return cast('SomeEntity', done)

        try:
            obj = self.raw[kind_name][name][version]
        except KeyError:
            raise self.loader.emit_catastrophic(
                f'could not resolve {kind_name} reference {name}:{version}') \
                from None
        else:
            schema_obj = self.convert(obj)
            self.inv.add(schema_obj)
            return cast('SomeEntity', schema_obj)

    def _get(self, data: desc_dict, key: str, typ: type[V],
             default: V | EllipsisType = Ellipsis) -> V:
        if key in data:
            if isinstance(data[key], typ):
                return data[key]
            raise self.loader.emit_catastrophic(
                f'expected {key} to be of type {typ}, but '
                f'got {type(data[key])}')
        if default is Ellipsis:
            raise self.loader.emit_catastrophic(f'missing key {key!r}')
        return cast('V', default)

    def _validate_datainfotype(self, name: str) -> None:
        """Ensure that a datainfo with the given name is registered."""
        if name in ('any', 'none', 'parent', 'number'):
            return
        if (name not in self.raw.get('Datainfo', {})
                and self.inv.get(Datainfo, name, 1) is None):
            raise self.loader.emit_catastrophic(
                f'no datainfo type with name {name!r} exists')

    def _get_datainfo(self, data: desc_dict, key: str) -> dict[str, Any]:
        if spec := data.get(key):
            if isinstance(spec, dict):
                if 'type' not in spec:
                    raise self.loader.emit_catastrophic(
                        f'missing "type" in datainfo spec for {key!r}')
                self._validate_datainfotype(spec['type'])
                return spec
            if isinstance(spec, str):
                self._validate_datainfotype(spec)
                return {'type': spec}
            raise self.loader.emit_catastrophic(
                f'expected {key} to be of type dict or str, but '
                f'got {type(data[key])}')
        raise self.loader.emit_catastrophic(f'missing key {key!r}')

    def _get_dataty(self, data: desc_dict, key: str) -> Dataty:
        if spec := data.get(key):
            try:
                return Dataty.from_desc(spec)
            except ValueError:
                raise self.loader.emit_catastrophic(
                    f'invalid dataty specification for {key!r}: {spec!r}') \
                    from None
        raise self.loader.emit_catastrophic(f'missing key {key!r}')

    def _mk_repository(self, data: desc_dict) -> Repository:
        repo = Repository(
            name=self._get(data, 'name', str),
            version=self._get(data, 'version', int),
            link=self._get(data, 'link', str, None),
            description=self._get(data, 'description', str),
            files=self._get(data, 'files', list, []),
            systems=[self._resolve(System, x)
                     for x in self._get(data, 'systems', list, [])],
            interfaces=[self._resolve(Interface, x)
                        for x in self._get(data, 'interfaces', list, [])],
            features=[self._resolve(Feature, x)
                      for x in self._get(data, 'features', list, [])],
            parameters=[self._resolve(Parameter, x)
                        for x in self._get(data, 'parameters', list, [])],
            postfixes=[self._resolve(ParameterPostfix, x)
                       for x in self._get(data, 'postfixes', list, [])],
            commands=[self._resolve(Command, x)
                      for x in self._get(data, 'commands', list, [])],
            properties=self._mk_properties(
                self._get(data, 'properties', dict, {})),
            datainfo=[self._resolve(Datainfo, x)
                      for x in self._get(data, 'datainfo', list, [])],
        )
        for system in repo.systems:
            self.inv.add_global(System, system.name)
        for interface in repo.interfaces:
            self.inv.add_global(Interface, interface.name)
        for feature in repo.features:
            self.inv.add_global(Feature, feature.name)
        for parameter in repo.parameters:
            self.inv.add_global(Parameter, parameter.name)
        for command in repo.commands:
            self.inv.add_global(Command, command.name)
        for prop in repo.properties.node:
            self.inv.add_global_props(SECNode, prop.name)
        for prop in repo.properties.system:
            self.inv.add_global_props(System, prop.name)
        for prop in repo.properties.module:
            self.inv.add_global_props(Module, prop.name)
        for prop in repo.properties.parameter:
            self.inv.add_global_props(Parameter, prop.name)
        for prop in repo.properties.command:
            self.inv.add_global_props(Command, prop.name)

        return repo

    def _mk_properties(self, data: desc_dict) -> Properties:
        return Properties(
            node=[self._resolve(Property, x)
                  for x in self._get(data, 'SECNode', list, [])],
            system=[self._resolve(Property, x)
                    for x in self._get(data, 'System', list, [])],
            module=[self._resolve(Property, x)
                    for x in self._get(data, 'Module', list, [])],
            parameter=[self._resolve(Property, x)
                       for x in self._get(data, 'Parameter', list, [])],
            command=[self._resolve(Property, x)
                     for x in self._get(data, 'Command', list, [])],
        )

    def _mk_system(self, data: desc_dict) -> System:
        bases = [self._resolve(System, x)
                 for x in self._get(data, 'bases', list, [])]
        # a system of systems may have no modules of its own
        modules = {name: self._resolve(Interface,
                                       x if isinstance(x, str) else {name: x})
                   for (name, x) in
                   self._get(data, 'modules', dict, {}).items()}
        # subsystems are written like modules (spec: "analogous to modules")
        systems = {name: self._resolve(System,
                                       x if isinstance(x, str) else {name: x})
                   for (name, x) in
                   self._get(data, 'systems', dict, {}).items()}
        return System(
            name=self._get(data, 'name', str),
            version=self._get(data, 'version', int),
            link=self._get(data, 'link', str, None),
            description=self._get(data, 'description', str),
            bases=bases,
            modules=modules,
            systems=systems,
        )

    def _mk_interface(self, data: desc_dict) -> Interface:
        base = self._get(data, 'base', object, None)
        return Interface(
            name=self._get(data, 'name', str),
            version=self._get(data, 'version', int),
            link=self._get(data, 'link', str, None),
            description=self._get(data, 'description', str),
            base=self._resolve(Interface, base) if base else None,
            parameters=[self._resolve(Parameter, x)
                        for x in self._get(data, 'parameters', list, [])],
            commands=[self._resolve(Command, x)
                      for x in self._get(data, 'commands', list, [])],
            properties=[self._resolve(Property, x)
                        for x in self._get(data, 'properties', list, [])],
        )

    def _mk_feature(self, data: desc_dict) -> Feature:
        return Feature(
            name=self._get(data, 'name', str),
            version=self._get(data, 'version', int),
            link=self._get(data, 'link', str, None),
            description=self._get(data, 'description', str),
            parameters=[self._resolve(Parameter, x)
                        for x in self._get(data, 'parameters', list, [])],
            commands=[self._resolve(Command, x)
                      for x in self._get(data, 'commands', list, [])],
            properties=[self._resolve(Property, x)
                        for x in self._get(data, 'properties', list, [])],
        )

    def _mk_parameter(self, data: desc_dict) -> Parameter:
        return Parameter(
            name=self._get(data, 'name', str),
            version=self._get(data, 'version', int),
            link=self._get(data, 'link', str, None),
            description=self._get(data, 'description', str),
            datainfo=self._get_datainfo(data, 'datainfo'),
            readonly=self._get(data, 'readonly', bool, default=False),
            optional=self._get(data, 'optional', bool, default=False),
            properties=[self._resolve(Property, x)
                        for x in self._get(data, 'properties', list, [])],
        )

    def _mk_parameterpostfix(self, data: desc_dict) -> ParameterPostfix:
        return ParameterPostfix(
            name=self._get(data, 'name', str),
            version=self._get(data, 'version', int),
            link=self._get(data, 'link', str, None),
            description=self._get(data, 'description', str),
            datainfo=self._get_datainfo(data, 'datainfo'),
            readonly=self._get(data, 'readonly', bool, default=False),
            properties=[self._resolve(Property, x)
                        for x in self._get(data, 'properties', list, [])],
        )

    def _mk_command(self, data: desc_dict) -> Command:
        return Command(
            name=self._get(data, 'name', str),
            version=self._get(data, 'version', int),
            link=self._get(data, 'link', str, None),
            description=self._get(data, 'description', str),
            argument=self._get_datainfo(data, 'argument'),
            result=self._get_datainfo(data, 'result'),
            optional=self._get(data, 'optional', bool, default=False),
            properties=[self._resolve(Property, x)
                        for x in self._get(data, 'properties', list, [])],
        )

    def _mk_property(self, data: desc_dict) -> Property:
        return Property(
            name=self._get(data, 'name', str),
            version=self._get(data, 'version', int),
            link=self._get(data, 'link', str, None),
            description=self._get(data, 'description', str),
            dataty=self._get_dataty(data, 'dataty'),
            optional=self._get(data, 'optional', bool, default=False),
            forced_value=self._get(data, 'value', object, default=None),
        )

    def _mk_datainfo(self, data: desc_dict) -> Datainfo:
        dprops = self._get(data, 'dataprops', dict)
        dataprops: dict[str, Dataprop] = {}
        for name, x in dprops.items():
            if not isinstance(x, dict):
                self.loader.emit(Severity.ERROR,
                                 f'invalid dataprop {name!r}: expected a '
                                 f'mapping, got {type(x).__name__}')
                continue
            dataprops[name] = Dataprop(
                dataty=self._get_dataty(x, 'dataty'),
                optional=self._get(x, 'optional', bool, default=False),
                default=self._get(x, 'default', object, default=None),
            )
        return Datainfo(
            name=self._get(data, 'name', str),
            version=self._get(data, 'version', int),
            link=self._get(data, 'link', str, None),
            description=self._get(data, 'description', str),
            dataty=self._get_dataty(data, 'dataty'),
            dataprops=dataprops,
        )
