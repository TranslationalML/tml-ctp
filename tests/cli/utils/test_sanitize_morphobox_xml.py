# Copyright 2023-2024 Lausanne University and Lausanne University Hospital, Switzerland & Contributors

# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0.

"""Tests for MorphoBox OB sanitizer."""

import os

import pydicom

from tml_ctp.cli.utils.sanitize_morphobox_xml import (
    parse_dat_script,
    sanitize_morphobox_dataset,
)


def test_parse_dat_script_reads_actions(test_dir):
    script = os.path.join(test_dir, "data", "dat_scripts", "anonymizer.script")
    rules = parse_dat_script(script)
    assert rules["00100010"][0] == "T"
    assert rules["00084000"][1] == "@remove()"


def test_sanitize_morphobox_syncs_from_dataset(test_dir):
    script = os.path.join(test_dir, "data", "dat_scripts", "anonymizer.script")
    xml = b"""<?xml version="1.0"?>
<MorphoResults>
  <PatientName>OLDNAME</PatientName>
  <StudyDate>19990101</StudyDate>
  <StudyTime>235959</StudyTime>
  <DebugString>verbose pipeline log</DebugString>
  <InputSeriesDescription>keep_me</InputSeriesDescription>
  <InputSyngoUIDString>&lt;Inst SopUid="1.1.1" StuUid="2.2.2" SerUid="3.3.3" SopCl="4.4.4" /&gt;</InputSyngoUIDString>
</MorphoResults>
"""
    ds = pydicom.Dataset()
    ds.PatientName = "NEWPN"
    ds.StudyDate = "20200101"
    ds.StudyTime = "120000"
    ds.SOPInstanceUID = "1.9.9.1"
    ds.StudyInstanceUID = "1.9.9.2"
    ds.SeriesInstanceUID = "1.9.9.3"
    ds.SOPClassUID = "1.2.3.4.5"
    ds.add_new((0x0021, 0x10), "LO", "DIAGNOSIS:uuid-should-clear")
    ds.add_new((0x0021, 0x11D6), "OB", xml)

    assert sanitize_morphobox_dataset(ds, dat_script_path=script)

    ob = bytes(ds[0x0021, 0x11D6].value)
    assert b"OLDNAME" not in ob
    assert b"NEWPN" in ob
    assert b"20200101" in ob
    assert b"verbose pipeline log" not in ob
    assert b"keep_me" in ob
    assert b"1.9.9.1" in ob
    assert b"1.9.9.2" in ob
    assert b"1.9.9.3" in ob
    assert ds[0x0021, 0x10].value == ""
