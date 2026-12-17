"""Tests for udev permission rule generation."""
from __future__ import annotations

import pwd
import os

from librevnactl import permissions


def test_prepare_rule_matches_all_librevna_vid_pids():
    user = pwd.getpwuid(os.getuid()).pw_name
    rule = permissions.prepare_rule(username=user)
    assert rule.filename == f"70-librevnactl-u{os.getuid()}.rules"
    assert f"u:{os.getuid()}:rw" in rule.text
    for vid, pid in (("1209", "4121"), ("0483", "4121"), ("0483", "564e")):
        assert f'ATTR{{idVendor}}=="{vid}", ATTR{{idProduct}}=="{pid}"' in rule.text
    assert 'ATTR{product}=="VNA"' in rule.text
