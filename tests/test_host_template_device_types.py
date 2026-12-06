"""The device types of a host template, as the auto-apply match reads them."""

import pytest
from routes.db.graphs import _host_template_device_types


def test_names_are_lower_cased_and_trimmed():
    assert _host_template_device_types('["Cisco_IOS", " cisco_nxos "]') == ["cisco_ios", "cisco_nxos"]


@pytest.mark.parametrize("raw", [None, "", "[]", "not json", '"cisco_ios"', '{"cisco_ios": true}', "3"])
def test_what_is_no_list_of_names_matches_every_device(raw):
    assert _host_template_device_types(raw) == []


def test_entries_that_are_not_text_are_left_out():
    assert _host_template_device_types('["cisco_ios", 3, null, ["x"], ""]') == ["cisco_ios"]
