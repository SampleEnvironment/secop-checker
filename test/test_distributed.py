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

"""Systems spread over several nodes, see secop_check/distributed.py."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from typing import TYPE_CHECKING, Any

import pytest

from secop_check import Severity, cmdline
from secop_check.distributed import (
    AssembledSystem,
    DistributedChecker,
    Status,
)

from .test_diagnostics import READABLE_MOD

if TYPE_CHECKING:
    from pathlib import Path

# two stations, each a sensor and a gauge, which are on different nodes
SCHEMA = """
---
kind: Repository
name: TestDistributed
version: 1
description: x
files: []
systems: [Sensor:1, Gauge:1, FineGauge:1, Station:1, Hall:1]
interfaces: []
features: []
parameters: []
postfixes: []
commands: []
datainfo: []
properties: {}
---
kind: System
name: Sensor
version: 1
description: x
modules:
  sensor: {definition: "Readable:1", description: x}
---
kind: System
name: Gauge
version: 1
description: x
modules:
  gauge: {definition: "Readable:1", description: x}
---
kind: System
name: FineGauge
version: 1
description: x
bases: ["Gauge:1"]
modules:
  fine: {definition: "Readable:1", description: x}
---
kind: System
name: Station
version: 1
description: x
systems:
  sensor: {definition: "Sensor:1", description: x}
  gauge: {definition: "Gauge:1", description: x}
---
kind: System
name: Hall
version: 1
description: x
systems:
  station1: {definition: "Station:1", description: x}
  station2: {definition: "Station:1", description: x, optional: true}
"""

HALL = 'HZB_hall1'


def entry(system: str, **modules: str) -> dict[str, Any]:
    return {'system': system, 'description': 'x', 'modules': modules}


def node(equipment_id: str, systems: dict[str, dict]) -> dict[str, Any]:
    return {
        'equipment_id': equipment_id, 'firmware': 'x', 'description': 'x',
        'modules': {'mod': deepcopy(READABLE_MOD)},
        'systems': systems,
    }


def sensors() -> dict[str, Any]:
    return node('sensors', {
        'sys': entry('Sensor:1', sensor='mod'),
        'station': entry('Station:1', sensor='sys'),
        HALL: entry('Hall:1', station1='station'),
    })


def gauges() -> dict[str, Any]:
    # other local names than on the sensor node
    return node('gauges', {
        'g': entry('Gauge:1', gauge='mod'),
        'place': entry('Station:1', gauge='g'),
        HALL: entry('Hall:1', station1='place'),
    })


@pytest.fixture
def schema(tmp_path: Path) -> str:
    path = tmp_path / 'schema.yaml'
    path.write_text(SCHEMA)
    return str(path)


def assemble(schema: str, *nodes: dict[str, Any],
             ) -> tuple[AssembledSystem, list[tuple[Severity, str]]]:
    """Return the outcome of the only root, and all diagnostics."""
    checker = DistributedChecker([schema], 'none')
    checker.check([(f'node{i}', '2.0', json.dumps(desc))
                   for i, desc in enumerate(nodes)])
    (system,) = checker.get_systems()
    return system, [(d.severity, d.msg) for d in checker.get_diags()]


def assert_invalid(schema: str, msg: str, *nodes: dict[str, Any]) -> None:
    system, diags = assemble(schema, *nodes)
    assert system.status is Status.INVALID
    assert any(sev is Severity.ERROR and msg in text for sev, text in diags), \
        diags


def test_complete(schema: str) -> None:
    system, diags = assemble(schema, sensors(), gauges())
    assert diags == []
    assert system == AssembledSystem(HALL, 'Hall', Status.COMPLETE,
                                     ['sensors', 'gauges'])


def test_incomplete(schema: str) -> None:
    system, diags = assemble(schema, sensors())
    assert system.status is Status.INCOMPLETE
    assert system.missing == [f'{HALL}.station1.gauge']
    assert diags == [(Severity.WARNING,
                      "no node provides the required role 'gauge'")]


def test_present_optional_subsystem_has_to_be_complete(schema: str) -> None:
    extended = gauges()
    extended['systems']['place2'] = entry('Station:1', gauge='g')
    extended['systems'][HALL]['modules']['station2'] = 'place2'
    system, _ = assemble(schema, sensors(), extended)
    assert system.status is Status.INCOMPLETE
    assert system.missing == [f'{HALL}.station2.sensor']


def test_subsystem_based_on_the_required_one(schema: str) -> None:
    fine = gauges()
    fine['systems']['g'] = entry('FineGauge:1', gauge='mod', fine='mod')
    system, diags = assemble(schema, sensors(), fine)
    assert (system.status, diags) == (Status.COMPLETE, [])


def test_two_roots(schema: str) -> None:
    others = [sensors(), gauges()]
    for desc in others:
        desc['equipment_id'] += '2'
        desc['systems']['HZB_hall2'] = desc['systems'].pop(HALL)
    checker = DistributedChecker([schema], 'none')
    checker.check([(desc['equipment_id'], '2.0', json.dumps(desc))
                   for desc in (sensors(), gauges(), *others)])
    assert [(s.name, s.status, s.nodes) for s in checker.get_systems()] == [
        (HALL, Status.COMPLETE, ['sensors', 'gauges']),
        ('HZB_hall2', Status.COMPLETE, ['sensors2', 'gauges2'])]


def test_one_role_on_two_nodes(schema: str) -> None:
    other = sensors()
    other['equipment_id'] = 'more_sensors'
    assert_invalid(schema, "'sensor' is provided by sensors (mod) and "
                   'more_sensors (mod)', sensors(), other, gauges())


def test_module_and_system_for_one_role(schema: str) -> None:
    other = gauges()
    other['systems']['place']['modules']['sensor'] = 'mod'
    assert_invalid(schema, "'sensor' is a module on gauges and a system on "
                   'sensors', sensors(), other)


def test_different_schemas(schema: str) -> None:
    other = gauges()
    other['systems'][HALL]['system'] = 'Station:1'
    assert_invalid(schema, "is a 'Hall:1' on sensors and a 'Station:1' on "
                   'gauges', sensors(), other)


def test_role_spelled_differently(schema: str) -> None:
    other = gauges()
    other['systems'][HALL]['modules'] = {'Station1': 'place'}
    assert_invalid(schema, 'differ only in case', sensors(), other)


def test_error_of_a_node_makes_its_systems_invalid(schema: str) -> None:
    other = gauges()
    other['modules']['mod']['interface_classes'] = []
    assert_invalid(schema, "requires interface 'Readable'", sensors(), other)


def test_dangling_and_circular_references(schema: str) -> None:
    other = gauges()
    del other['systems']['g']
    assert_invalid(schema, "maps to 'g'", sensors(), other)

    other = gauges()
    other['systems']['place']['modules']['loop'] = 'place'
    assert_invalid(schema, 'system contains itself', sensors(), other)


def test_only_a_cycle_is_reported(schema: str) -> None:
    looping = node('loop', {
        'a': entry('Station:1', x='b'), 'b': entry('Station:1', x='a')})
    checker = DistributedChecker([schema], 'none')
    checker.check([('loop', '2.0', json.dumps(looping))])
    assert {s.status for s in checker.get_systems()} == {Status.INVALID}


def test_unknown_schema(schema: str) -> None:
    nodes = [sensors(), gauges()]
    for desc in nodes:
        desc['systems'][HALL]['system'] = 'Unknown:1'
    system, _ = assemble(schema, *nodes)
    assert system.status is Status.UNVERIFIED


def test_nodes_linking_different_definitions(schema: str,
                                             tmp_path: Path) -> None:
    changed = tmp_path / 'changed.yaml'
    changed.write_text(SCHEMA.replace(
        'gauge: {definition: "Gauge:1", description: x}',
        'gauge: {definition: "Gauge:1", description: x, optional: true}'))
    nodes = [sensors(), gauges()]
    for desc, uri in zip(nodes, (schema, str(changed)), strict=True):
        desc['schemata'] = [uri]
    checker = DistributedChecker([], 'none')
    checker.check([('x', '2.0', json.dumps(desc)) for desc in nodes])
    assert checker.get_systems()[0].status is Status.INVALID
    assert any("the definitions of 'Station'" in d.msg
               for d in checker.get_diags())

    # another text is still the same definition
    changed.write_text(SCHEMA.replace('description: x', 'description: y'))
    checker = DistributedChecker([], 'none')
    checker.check([('x', '2.0', json.dumps(desc)) for desc in nodes])
    assert checker.get_systems()[0].status is Status.COMPLETE


def test_roots_spelled_differently(schema: str) -> None:
    other = gauges()
    other['systems']['hzb_hall1'] = other['systems'].pop(HALL)
    checker = DistributedChecker([schema], 'none')
    checker.check([('x', '2.0', json.dumps(desc))
                   for desc in (sensors(), other)])
    assert [s.status for s in checker.get_systems()] == [Status.INVALID] * 2


def test_same_node_twice(schema: str) -> None:
    system, diags = assemble(schema, sensors(), sensors(), gauges())
    assert system.status is Status.COMPLETE
    assert [text for _, text in diags] == [
        'node1 has the equipment_id of another node and is left out']


def test_cli(schema: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
             capsys: pytest.CaptureFixture[str]) -> None:
    files = []
    for desc in (sensors(), gauges()):
        path = tmp_path / f"{desc['equipment_id']}.json"
        path.write_text(json.dumps(desc))
        files.append(str(path))

    def run(*args: str) -> str:
        monkeypatch.setattr(sys, 'argv', ['secop-check', '--schema', schema,
                                          *args])
        cmdline.main()
        return capsys.readouterr().out

    assert json.loads(run('--json', *files)) == {'assembled': {
        'name': HALL, 'system': 'Hall', 'status': 'complete',
        'nodes': ['sensors', 'gauges'], 'missing': []}}
    assert 'complete' in run(*files)

    # one node alone
    assert json.loads(run('--json', files[0]))['severity'] == 'WARNING'
    assert json.loads(run('--json', '--strict', files[0]))['severity'] == \
        'ERROR'
