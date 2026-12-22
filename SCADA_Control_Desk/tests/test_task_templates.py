"""Consistency checks for the command type / task template constants."""
import pytest

from scada import TASK_PARAM_SOURCES, TASK_TEMPLATES, CommandType

ALL_TEMPLATES = [
    (cmd_type, variant, template)
    for cmd_type, variants in TASK_TEMPLATES.items()
    for variant, template in variants.items()
]


def test_task_creating_command_types_have_templates():
    assert set(TASK_TEMPLATES) == {
        CommandType.PICK_AND_PLACE, CommandType.STAGING_TO_OCR}


def test_type_3_has_no_template():
    assert CommandType.OCR_TO_RACK not in TASK_TEMPLATES


@pytest.mark.parametrize("cmd_type, variant, template", ALL_TEMPLATES)
def test_template_has_name(cmd_type, variant, template):
    assert isinstance(template["name"], str) and template["name"]


@pytest.mark.parametrize("cmd_type, variant, template", ALL_TEMPLATES)
def test_template_params_use_known_sources(cmd_type, variant, template):
    unknown = set(template["params"].values()) - set(TASK_PARAM_SOURCES)
    assert not unknown


def test_template_names_are_unique():
    names = [template["name"] for _, _, template in ALL_TEMPLATES]
    assert len(names) == len(set(names))


def test_command_type_from_register_value():
    assert CommandType(1) is CommandType.PICK_AND_PLACE
    assert CommandType.STAGING_TO_OCR == 2
    with pytest.raises(ValueError):
        CommandType(9)
