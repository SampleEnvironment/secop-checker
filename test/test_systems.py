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

# ruff: noqa: ANN201  -- pytest test methods don't need -> None

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from secop_check import Severity
from secop_check.checker import Checker

from .test_diagnostics import (
    MIN_NODE,
    NODE_PROPS,
    READABLE_MOD,
    assert_has,
    check,
)

HERE = Path(__file__).parent
ERROR = Severity.ERROR
WARNING = Severity.WARNING

SYSTEM_FIXTURE = str(HERE / 'data' / 'test_system.yaml')
TEMP_SYSTEMS_FIXTURE = str(HERE / 'data' / 'test_temp_systems.yaml')


class TestSystems:
    """Tests for the SystemChecker visitor."""

    def test_empty_systems(self):
        """Empty systems dict produces no diagnostics."""
        d = deepcopy(MIN_NODE)
        d['systems'] = {}
        assert len(check(d, version='2.0')) == 0

    def test_valid_system(self):
        """Valid system with all required modules mapped passes."""
        d = {
            'modules': {
                'my_main': READABLE_MOD,
                'my_extra': READABLE_MOD,
            },
            'systems': {
                'test': {
                    'description': 'a test system',
                    'system': 'TestSystem:1',
                    'modules': {
                        'main': 'my_main',
                        'extra': 'my_extra',
                    },
                },
            },
            **NODE_PROPS,
        }
        diags = check(d, SYSTEM_FIXTURE, version='2.0')
        assert not diags

    def test_valid_system_optional_missing(self):
        """Optional module not mapped is OK."""
        d = {
            'modules': {
                'my_main': READABLE_MOD,
            },
            'systems': {
                'test': {
                    'description': 'a test system',
                    'system': 'TestSystem:1',
                    'modules': {
                        'main': 'my_main',
                    },
                },
            },
            **NODE_PROPS,
        }
        diags = check(d, SYSTEM_FIXTURE, version='2.0')
        assert not diags

    def test_system_entry_not_dict(self):
        """Non-dict system entry is an error."""
        d = deepcopy(MIN_NODE)
        d['systems'] = {'bad': 'not a dict'}
        assert_has(check(d, SYSTEM_FIXTURE, version='2.0'),
                   (ERROR, 'systems entry must be an object', 'System bad'))

    def test_missing_system_key(self):
        """System entry without 'system' key is an error."""
        d = deepcopy(MIN_NODE)
        d['systems'] = {'bad': {'modules': {}}}
        assert_has(check(d, SYSTEM_FIXTURE, version='2.0'),
                   (ERROR, "missing required key 'system'", 'System bad'))

    def test_bad_system_reference(self):
        """Reference to non-existent system is an error."""
        d = {
            'modules': {},
            'systems': {
                'test': {
                    'description': 'x',
                    'system': 'NoSuchSystem:42',
                    'modules': {},
                },
            },
            **NODE_PROPS,
        }
        assert_has(check(d, SYSTEM_FIXTURE, version='2.0'),
                   (ERROR, "references unknown system 'NoSuchSystem:42'",
                    'System test'))

    def test_system_name_clash(self):
        """System name clashing with module name is an error."""
        d = deepcopy(MIN_NODE)
        d['modules']['my_main'] = {
            'accessibles': {},
            'description': 'x', 'interface_classes': [],
            'features': [], 'implementation': 'x',
        }
        d['systems'] = {
            'my_main': {
                'description': 'x',
                'system': 'TestSystem:1',
                'modules': {'main': 'my_main'},
            },
        }
        assert_has(check(d, SYSTEM_FIXTURE, version='2.0'),
                   (ERROR, 'system name clashes with existing module',
                    'System my_main'),
                   (ERROR, "requires interface 'Readable'",
                    'System my_main:Module main'))

    def test_missing_required_module(self):
        """Required module not in mapping: other nodes can have it."""
        d = {
            'modules': {},
            'systems': {
                'test': {
                    'description': 'x',
                    'system': 'TestSystem:1',
                    'modules': {},
                },
            },
            **NODE_PROPS,
        }
        assert_has(check(d, SYSTEM_FIXTURE, version='2.0'),
                   (WARNING, "missing required module 'main' in "
                    "'modules' mapping", 'System test'))

    def test_module_maps_to_nonexistent(self):
        """Module mapping points to non-existent module name."""
        d = {
            'modules': {},
            'systems': {
                'test': {
                    'description': 'x',
                    'system': 'TestSystem:1',
                    'modules': {'main': 'no_such_mod'},
                },
            },
            **NODE_PROPS,
        }
        assert_has(check(d, SYSTEM_FIXTURE, version='2.0'),
                   (ERROR, "module 'main' maps to non-existent "
                    "module 'no_such_mod'", 'System test'))

    def test_extra_module_mapping(self):
        """Extra entries in modules mapping produce a warning."""
        d = {
            'modules': {
                'my_main': READABLE_MOD,
            },
            'systems': {
                'test': {
                    'description': 'x',
                    'system': 'TestSystem:1',
                    'modules': {
                        'main': 'my_main',
                        'ghost': 'my_main',
                    },
                },
            },
            **NODE_PROPS,
        }
        assert_has(check(d, SYSTEM_FIXTURE, version='2.0'),
                   (WARNING, "module 'ghost' is not defined in system "
                    "'TestSystem:1'", 'System test'),
        )

    def test_modules_not_a_dict(self):
        """Non-dict modules value is an error."""
        d = deepcopy(MIN_NODE)
        d['systems'] = {
            'test': {
                'description': 'x',
                'system': 'TestSystem:1',
                'modules': 'not_a_dict',
            },
        }
        assert_has(check(d, SYSTEM_FIXTURE, version='2.0'),
                   (ERROR, "'modules' in systems must be an object",
                    'System test'))


STATUS_ACS = {
    'description': 's',
    'datainfo': {
        'type': 'tuple',
        'members': [
            {'type': 'enum', 'members': {'IDLE': 100, 'ERROR': 400}},
            {'type': 'string'},
        ],
    },
    'readonly': True,
}


def _valid_te_node() -> dict:
    """Build a valid TemperatureEnvironment SECNode."""
    return {
        'modules': {
            'temperature_reg': {
                'accessibles': {
                    'value': {'description': 'x',
                              'datainfo': {'type': 'double', 'unit': 'K'},
                              'readonly': True},
                    'status': STATUS_ACS,
                    'target': {'description': 't',
                               'datainfo': {'type': 'double', 'unit': 'K'},
                               'readonly': False},
                    'stop': {'description': 's',
                             'datainfo': {'type': 'command'}},
                },
                'interface_classes': ['Drivable'],
                'features': [],
                'implementation': 'x',
                'description': 'x',
                'meaning': {'function': 'temperature_regulation'},
            },
            'temperature_sample': {
                'accessibles': {
                    'value': {'description': 'x',
                              'datainfo': {'type': 'double', 'unit': 'K'},
                              'readonly': True},
                    'status': STATUS_ACS,
                },
                'interface_classes': ['Readable'],
                'features': [],
                'implementation': 'x',
                'description': 'x',
                'meaning': {'function': 'temperature'},
            },
        },
        'systems': {
            'te': {
                'description': 'a temperature environment',
                'system': 'TemperatureEnvironment:0',
                'modules': {
                    'temperature_reg': 'temperature_reg',
                    'temperature_sample': 'temperature_sample',
                },
            },
        },
        **NODE_PROPS,
    }


class TestSystemSpecs:
    """Tests for SystemChecker spec validation."""

    def test_te_valid(self):
        """Valid TE system produces no diagnostics."""
        assert not check(_valid_te_node(), TEMP_SYSTEMS_FIXTURE,
                         version='2.0')

    def test_te_param_wrong_type(self):
        """Parameter datainfo type mismatch on system module."""
        d = _valid_te_node()
        di = d['modules']['temperature_sample']['accessibles']['value']['datainfo']
        di.clear()
        di.update({'type': 'string'})
        assert_has(check(d, TEMP_SYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, "datainfo type is 'string', expected 'double' "
                    'from system definition',
                    'System te:Module temperature_sample:Parameter value'),
                   (ERROR, "missing datainfo property 'unit' "
                    "(expected 'K' from system definition)",
                    'System te:Module temperature_sample:Parameter value'))

    def test_te_param_wrong_unit(self):
        """Parameter datainfo unit mismatch on system module."""
        d = _valid_te_node()
        di = d['modules']['temperature_sample']['accessibles']['value']['datainfo']
        di['unit'] = 'degC'
        assert_has(check(d, TEMP_SYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, "datainfo.unit is 'degC', expected 'K' "
                    'from system definition',
                    'System te:Module temperature_sample:Parameter value'))

    def test_te_param_missing_unit(self):
        """Parameter missing required datainfo key on system module."""
        d = _valid_te_node()
        di = d['modules']['temperature_sample']['accessibles']['value']['datainfo']
        del di['unit']
        assert_has(check(d, TEMP_SYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, "missing datainfo property 'unit' (expected 'K' "
                    'from system definition)',
                    'System te:Module temperature_sample:Parameter value'))

    def test_te_missing_required_param(self):
        """Missing required parameter on system module."""
        d = _valid_te_node()
        del d['modules']['temperature_sample']['accessibles']['value']
        assert_has(check(d, TEMP_SYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, 'parameter is required by the system definition',
                    'System te:Module temperature_sample:Parameter value'),
                   (ERROR, 'missing required parameter value '
                    'from Interface Readable',
                    'Module temperature_sample'))

    def test_te_module_property_wrong(self):
        """Module property forced value mismatch on system module."""
        d = _valid_te_node()
        d['modules']['temperature_sample']['meaning'] = {'function': 'bad'}
        assert_has(check(d, TEMP_SYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, "value does not match system definition: "
                    "{'function': ('bad', 'temperature')}",
                    'System te:Module temperature_sample:Property meaning'),
                   (ERROR, 'expected struct with fields: function',
                    'Module temperature_sample:Property meaning'))

    def test_te_module_property_extra_keys(self):
        """Module property with valid extra keys beyond forced value is OK."""
        d = _valid_te_node()
        d['modules']['temperature_sample']['meaning'] = {
            'function': 'temperature',
            'importance': 3,
        }
        assert not check(d, TEMP_SYSTEMS_FIXTURE, version='2.0')

    def test_te_module_property_missing(self):
        """Module property missing on system module."""
        d = _valid_te_node()
        del d['modules']['temperature_sample']['meaning']
        assert_has(check(d, TEMP_SYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, 'property does not exist, expected '
                   "{'function': 'temperature'} from system definition",
                   'System te:Module temperature_sample:Property meaning'))


SUBSYSTEMS_FIXTURE = str(HERE / 'data' / 'test_subsystems.yaml')


def _sensor_mod(**extra: object) -> dict[str, Any]:
    mod: dict[str, Any] = deepcopy(READABLE_MOD)
    accessibles: dict[str, Any] = mod['accessibles']
    accessibles['_gain'] = {
        'description': 'g', 'datainfo': {'type': 'double'}, 'readonly': True}
    accessibles.update(extra)
    return mod


def _assembly_node() -> dict:
    return {
        'modules': {'s1': _sensor_mod()},
        'systems': {
            's1_system': {'description': 'x', 'system': 'Sensor:1',
                          'modules': {'sensor': 's1'}},
            'assembly': {'description': 'x', 'system': 'Assembly:1',
                         'modules': {'main': 's1_system'}},
        },
        **NODE_PROPS,
    }


class TestSubsystems:
    """Systems of systems, and references in system part definitions."""

    def test_valid_assembly(self):
        """Subsystem parts map to systems; optional ones may be left out."""
        assert not check(_assembly_node(), SUBSYSTEMS_FIXTURE, version='2.0')

    def test_missing_required_subsystem(self):
        d = _assembly_node()
        d['systems']['assembly']['modules'] = {}
        assert_has(check(d, SUBSYSTEMS_FIXTURE, version='2.0'),
                   (WARNING, "missing required subsystem 'main'",
                    'System assembly'))

    def test_subsystem_mapped_to_module(self):
        d = _assembly_node()
        d['systems']['assembly']['modules']['main'] = 's1'
        assert_has(check(d, SUBSYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, ("subsystem 'main' maps to 's1', which is not a "
                     'system of this node'), 'System assembly'))

    def test_subsystem_of_wrong_kind(self):
        d = _assembly_node()
        d['modules']['g1'] = deepcopy(READABLE_MOD)
        d['systems']['g1_system'] = {'description': 'x', 'system': 'Gauge',
                                     'modules': {'gauge': 'g1'}}
        d['systems']['assembly']['modules']['spare'] = 'g1_system'
        assert_has(check(d, SUBSYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, ("subsystem 'spare' maps to 'g1_system', which is "
                     "a 'Gauge' system, expected Sensor:1"), 'System assembly'))

    def test_plain_reference_required(self):
        """A plain 'name:version' reference uses the definition's optional."""
        d = _assembly_node()
        del d['modules']['s1']['accessibles']['_gain']
        assert_has(check(d, SUBSYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, 'parameter is required by the system definition',
                    'System s1_system:Module sensor:Parameter _gain'))

    def test_plain_reference_datainfo(self):
        d = _assembly_node()
        d['modules']['s1']['accessibles']['_gain']['datainfo'] = {
            'type': 'string'}
        assert_has(check(d, SUBSYSTEMS_FIXTURE, version='2.0'),
                   # from the repository's parameter definition
                   (ERROR, "expected datainfo type 'double', got 'string'",
                    'Module s1:Parameter _gain'),
                   # from the system definition
                   (ERROR, ("datainfo type is 'string', expected 'double' "
                     'from system definition'),
                    'System s1_system:Module sensor:Parameter _gain'))

    def test_number_type(self):
        """'number' accepts double, int and scaled, nothing else."""
        for datainfo in ({'type': 'double'},
                         {'type': 'int', 'min': 0, 'max': 10},
                         {'type': 'scaled', 'min': 0, 'max': 10,
                          'scale': 0.1}):
            d = _assembly_node()
            d['modules']['s1']['accessibles']['value']['datainfo'] = datainfo
            assert not check(d, SUBSYSTEMS_FIXTURE, version='2.0'), datainfo
        d = _assembly_node()
        d['modules']['s1']['accessibles']['value']['datainfo'] = {
            'type': 'string'}
        assert_has(check(d, SUBSYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, ("datainfo type is 'string', expected 'number' "
                     'from system definition'),
                    'System s1_system:Module sensor:Parameter value'))

    def test_members_may_carry_more_properties(self):
        """Members are checked against what the definition states only."""
        d = _assembly_node()
        d['modules']['s1'] = _sensor_mod(
            _readings={'description': 'r', 'readonly': True, 'datainfo': {
                'type': 'array', 'minlen': 0, 'maxlen': 10,
                'members': {'type': 'double', 'unit': 'K', 'min': 0}}},
            _setup={'description': 's', 'readonly': False, 'datainfo': {
                'type': 'struct', 'members': {
                    'gain': {'type': 'double', 'unit': 'V'},
                    'name': {'type': 'string', 'maxchars': 10},
                    'extra': {'type': 'bool'}}}},
            _pair={'description': 'p', 'readonly': True, 'datainfo': {
                'type': 'tuple', 'members': [
                    {'type': 'double', 'unit': 'A'}, {'type': 'string'}]}},
        )
        assert not check(d, SUBSYSTEMS_FIXTURE, version='2.0')

    def test_members_mismatch(self):
        d = _assembly_node()
        d['modules']['s1'] = _sensor_mod(
            _readings={'description': 'r', 'readonly': True, 'datainfo': {
                'type': 'array', 'maxlen': 10, 'members': {'type': 'string'}}},
            _setup={'description': 's', 'readonly': False, 'datainfo': {
                'type': 'struct', 'members': {
                    'gain': {'type': 'double'}}}},
            _pair={'description': 'p', 'readonly': True, 'datainfo': {
                'type': 'tuple', 'members': [{'type': 'double'}]}},
        )
        sctx = 'System s1_system:Module sensor:Parameter '
        assert_has(check(d, SUBSYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, ("datainfo.members type is 'string', expected "
                     "'double' from system definition"), sctx + '_readings'),
                   (ERROR, "datainfo.members lacks struct member 'name'",
                    sctx + '_setup'),
                   (ERROR, 'datainfo.members has 1 elements, expected 2',
                    sctx + '_pair'))


def test_repository_files_relative_to_url(monkeypatch: pytest.MonkeyPatch):
    """Files of a repository loaded from a URL are next to the repository."""
    import secop_check.schema  # noqa: PLC0415

    base = 'https://example.org/schema/'
    served = {base + 'repo.yaml': SUBSYSTEMS_FIXTURE.replace(
        'test_subsystems.yaml', 'test_system.yaml')}
    requested = []

    def fake_open(uri: str) -> object:
        requested.append(uri)
        return Path(served[uri]).open(encoding='utf-8')

    monkeypatch.setattr(secop_check.schema, 'requests_open', fake_open)
    d = deepcopy(MIN_NODE)
    d['schemata'] = [base + 'repo.yaml']
    check(d, version='2.0')
    assert requested == [base + 'repo.yaml']

    # a repository listing a file: it must be fetched from the same folder
    with Path(SUBSYSTEMS_FIXTURE).open(encoding='utf-8') as f:
        repo = f.read().replace('files: []', 'files:\n  - more.yaml', 1)
    served[base + 'repo.yaml'] = str(HERE / 'data' / '_url_repo.yaml')
    Path(served[base + 'repo.yaml']).write_text(repo, encoding='utf-8')
    served[base + 'more.yaml'] = str(HERE / 'data' / 'test_system.yaml')
    try:
        requested.clear()
        check(d, version='2.0')
    finally:
        Path(served[base + 'repo.yaml']).unlink()
    assert requested == [base + 'repo.yaml', base + 'more.yaml']

    def test_missing_roles_severity(self):
        """Strict mode makes a missing role an error, None ignores it."""
        d = _assembly_node()
        d['systems']['assembly']['modules'] = {}
        for severity in (ERROR, None):
            c = Checker('2.0', [SUBSYSTEMS_FIXTURE], 'none',
                        missing_roles=severity)
            c.check(json.dumps(d))
            assert [d.severity for d in c.get_diags()] == \
                ([severity] if severity else [])

    def test_system_containing_itself(self):
        d = _assembly_node()
        d['systems']['s1_system']['modules']['loop'] = 'assembly'
        diags = check(d, SUBSYSTEMS_FIXTURE, version='2.0')
        assert_has(diags,
                   (ERROR, 'system contains itself', 'System s1_system'),
                   (ERROR, 'system contains itself', 'System assembly'),
                   (WARNING, "module 'loop' is not defined in system",
                    'System s1_system'))

    def test_extra_role_mapped_to_nothing(self):
        d = _assembly_node()
        d['systems']['assembly']['modules']['extra'] = 'gone'
        assert_has(check(d, SUBSYSTEMS_FIXTURE, version='2.0'),
                   (ERROR, "'extra' maps to 'gone', which is neither",
                    'System assembly'),
                   (WARNING, "module 'extra' is not defined in system",
                    'System assembly'))
