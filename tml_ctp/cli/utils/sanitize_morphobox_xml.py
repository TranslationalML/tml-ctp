#!/usr/bin/env python3

# Copyright 2023-2024 Lausanne University and Lausanne University Hospital, Switzerland & Contributors
#
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0.

"""Align MorphoBox embedded MorphoResults XML with TML-CTP DAT (.script) rules.

Run this **after** DicomAnonymizerTool (CTP) so top-level DICOM tags already
reflect @hash / @incrementdate / etc., then copy those outcomes into the OB
XML fragment Siemens stores in private tag (0021,11D6) (and related fields).

See dat_scripts/DicomAnonymizer_Whitelist_extended.script for the reference
policy when no custom script is passed.
"""

from __future__ import annotations

import argparse
import html
import os
import re
from pathlib import Path
from typing import Dict, Optional, Tuple
import xml.etree.ElementTree as ET

import pydicom
from pydicom.datadict import dictionary_keyword
from pydicom.tag import Tag


# Morpho XML element name -> DICOM tag number (8 hex digits, group+element).
# Only elements that should follow the DAT rule for that tag.
MORPHO_XML_TO_DICOM_HEX: Dict[str, str] = {
    "PatientName": "00100010",
    "StudyDate": "00080020",
    "StudyTime": "00080030",
    "Gender": "00100040",
    "Age": "00101010",
    "PatientBirthDate": "00100030",
    "PatientID": "00100020",
    "StationName": "00081010",
    "StudyDescription": "00081030",
    "SeriesDescription": "0008103e",
    "SeriesDate": "00080021",
    "ContentDate": "00080023",
    "AcquisitionDate": "00080022",
    "InstanceCreationDate": "00080012",
    "SOPInstanceUID": "00080018",
    "StudyInstanceUID": "0020000d",
    "SeriesInstanceUID": "0020000e",
    "FrameOfReferenceUID": "00200052",
    "DeviceUID": "00181002",
}

# DAT @keep on these means “do not replace workflow text” — they describe the
# *input* series, not necessarily this instance’s SeriesDescription / SeriesNumber.
MORPHO_KEEP_XML_ONLY = frozenset({"InputSeriesDescription", "InputSeriesNumber"})

# Morpho XML element -> treat like this DICOM tag for @remove / @empty (no keyword sync).
MORPHO_XML_ANALOG_REMOVE: Dict[str, str] = {
    # Long pipeline log; treat like IdentifyingComments (00084000 @remove).
    "DebugString": "00084000",
    # Optional message bucket.
    "MyGeneralInfoMessages": "00084000",
}


_DAT_ELEMENT_LINE = re.compile(
    r'<e\s+en="(?P<en>T|F)"\s+t="(?P<tag>[0-9a-fA-F]{8})"\s+n="[^"]*"\s*>(?P<body>[^<]*)</e>\s*'
)


def find_default_dat_script() -> Optional[str]:
    """Locate dat_scripts/DicomAnonymizer_Whitelist_extended.script near the repo."""
    env = os.environ.get("TML_CTP_DAT_SCRIPT")
    if env and os.path.isfile(env):
        return env
    here = Path(__file__).resolve()
    for idx in range(3, 8):
        if idx >= len(here.parents):
            break
        candidate = here.parents[idx] / "dat_scripts" / "DicomAnonymizer_Whitelist_extended.script"
        if candidate.is_file():
            return str(candidate)
    return None


def parse_dat_script(script_path: str) -> Dict[str, Tuple[str, str]]:
    """Parse `<e en=... t=...>` lines into tag_hex -> (enabled T|F, action body)."""
    rules: Dict[str, Tuple[str, str]] = {}
    with open(script_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            m = _DAT_ELEMENT_LINE.match(line)
            if not m:
                continue
            tag = m.group("tag").lower()
            rules[tag] = (m.group("en"), m.group("body").strip())
    return rules


def _hex_to_keyword(tag_hex: str) -> Optional[str]:
    try:
        g = int(tag_hex[:4], 16)
        e = int(tag_hex[4:], 16)
        return dictionary_keyword(Tag(g, e))
    except Exception:
        return None


def _format_ds_value(ds: pydicom.Dataset, keyword: Optional[str]) -> str:
    if not keyword or keyword not in ds:
        return ""
    val = getattr(ds, keyword)
    if val is None:
        return ""
    if isinstance(val, pydicom.multival.MultiValue):
        return "\\".join(str(x) for x in val)
    return str(val)


def _action_is_remove(action: str) -> bool:
    return "@remove()" in action.lower()


def _action_is_empty(action: str) -> bool:
    return "@empty()" in action.lower()


def _action_is_keep(action: str) -> bool:
    return "@keep()" in action.lower()


def _clear_xml_element(elem: ET.Element) -> None:
    elem.text = ""
    elem.tail = ""
    for ch in list(elem):
        elem.remove(ch)


def apply_dat_rule_to_morpho_leaf(
    elem: ET.Element,
    tag_hex: str,
    rules: Dict[str, Tuple[str, str]],
    ds: pydicom.Dataset,
    morpho_tag: str,
) -> None:
    """Apply one DAT rule to a Morpho XML element (leaf or simple container)."""
    entry = rules.get(tag_hex.lower())
    if not entry:
        return
    enabled, action = entry
    if enabled != "T":
        # DAT leaves this tag untouched — keep embedded XML as-is.
        return

    if morpho_tag in MORPHO_KEEP_XML_ONLY and _action_is_keep(action):
        return

    keyword = _hex_to_keyword(tag_hex)

    if _action_is_remove(action):
        if list(elem):
            _clear_xml_element(elem)
        else:
            elem.text = ""
        return
    if _action_is_empty(action):
        if list(elem):
            _clear_xml_element(elem)
        else:
            elem.text = ""
        return
    if _action_is_keep(action):
        if keyword and keyword in ds:
            elem.text = _format_ds_value(ds, keyword)
        return
    # Transforms (@hash, @incrementdate, @hashuid, @always, …): ds already updated by DAT.
    if keyword and keyword in ds:
        elem.text = _format_ds_value(ds, keyword)
    else:
        elem.text = ""


def _sync_syngo_uid_string(text: Optional[str], ds: pydicom.Dataset) -> Optional[str]:
    """Apply @hashuid-equivalent outcome using current UIDs on this instance."""
    if not text or not text.strip():
        return text
    raw = html.unescape(text.strip())
    sop = str(ds.get("SOPInstanceUID", "") or "")
    stu = str(ds.get("StudyInstanceUID", "") or "")
    ser = str(ds.get("SeriesInstanceUID", "") or "")
    scl = str(ds.get("SOPClassUID", "") or "")
    dev = str(ds.get("DeviceUID", "") or "")

    raw = re.sub(r'SopUid="[^"]*"', f'SopUid="{sop}"', raw, count=1)
    raw = re.sub(r'StuUid="[^"]*"', f'StuUid="{stu}"', raw, count=1)
    raw = re.sub(r'SerUid="[^"]*"', f'SerUid="{ser}"', raw, count=1)
    raw = re.sub(r'SopCl="[^"]*"', f'SopCl="{scl}"', raw, count=1)
    if dev:
        raw = re.sub(r'DevL="CF::[^"]*"', f'DevL="CF::{dev}"', raw, count=1)
    else:
        raw = re.sub(r'DevL="CF::[^"]*"', 'DevL="CF::"', raw, count=1)

    # Store back escaped as Siemens does (outer Morpho XML treats this as text).
    # Minimal escape matching common Morpho exports.
    esc = (
        raw.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
    return esc


def strip_illegal_xml_1_0_chars(s: str) -> str:
    """XML 1.0 allowed chars (same idea as extract_morphoresults notebook)."""
    out = []
    for ch in s:
        code = ord(ch)
        if ch in "\t\n\r" or (0x20 <= code <= 0xD7FF) or (0xE000 <= code <= 0xFFFD):
            out.append(ch)
    return "".join(out)


def morpho_xml_bytes_from_ob(xml_bytes: bytes) -> Tuple[bytes, int, int]:
    """Return (slice of Morpho XML utf-8 bytes, start index, end index exclusive)."""
    start_ix = xml_bytes.find(b"<?xml")
    if start_ix == -1:
        start_ix = xml_bytes.find(b"<MorphoResults")
    if start_ix == -1:
        raise ValueError("No MorphoResults XML start in OB value.")
    end_ix = xml_bytes.rfind(b"</MorphoResults>")
    if end_ix == -1:
        raise ValueError("No </MorphoResults> end in OB value.")
    end_ix += len(b"</MorphoResults>")
    return xml_bytes[start_ix:end_ix], start_ix, end_ix


def sanitize_morpho_ob_element(
    elem: pydicom.dataelem.DataElement,
    rules: Dict[str, Tuple[str, str]],
    ds: pydicom.Dataset,
) -> bool:
    """Rewrite OB value if it contains MorphoResults.

    Any OB element (not only group 0021) is processed when its payload contains
    the ``<MorphoResults`` marker — Siemens MR Neuro typically uses (0021,11D6).
    """
    if elem.VR != "OB" or not isinstance(elem.value, (bytes, bytearray)):
        return False
    if b"<MorphoResults" not in elem.value:
        return False

    xml_bytes = bytes(elem.value)
    frag, start_ix, end_ix = morpho_xml_bytes_from_ob(xml_bytes)
    text = frag.decode("utf-8", errors="strict")
    text = strip_illegal_xml_1_0_chars(text)
    root = ET.fromstring(text)

    # --- leaf tags with explicit DICOM mapping ---
    for morpho_name, dicom_hex in MORPHO_XML_TO_DICOM_HEX.items():
        for node in root.iter(morpho_name):
            if list(node):
                continue
            apply_dat_rule_to_morpho_leaf(node, dicom_hex, rules, ds, morpho_name)

    # --- analog @remove fields ---
    for morpho_name, analog_hex in MORPHO_XML_ANALOG_REMOVE.items():
        for node in root.iter(morpho_name):
            apply_dat_rule_to_morpho_leaf(node, analog_hex, rules, ds, morpho_name)

    # --- InputSyngoUIDString: UIDs must match hashed top-level UIDs ---
    syngo_entry = rules.get("00080018", ("T", "@hashuid(@UIDROOT,this)"))
    if syngo_entry[0] == "T":
        for node in root.iter("InputSyngoUIDString"):
            if list(node):
                continue
            node.text = _sync_syngo_uid_string(node.text, ds)

    # Serialize without changing MorphoResults attributes order if possible.
    ET.register_namespace("xsd", "http://www.w3.org/2001/XMLSchema")
    ET.register_namespace("xsi", "http://www.w3.org/2001/XMLSchema-instance")
    new_frag = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    new_ob = xml_bytes[:start_ix] + new_frag + xml_bytes[end_ix:]
    elem.value = new_ob
    return True


def sanitize_morphobox_dataset(
    ds: pydicom.Dataset,
    dat_script_path: Optional[str] = None,
) -> bool:
    """Sanitize embedded MorphoResults in ds. Returns True if any OB updated."""
    script = dat_script_path or find_default_dat_script()
    if not script or not os.path.isfile(script):
        raise FileNotFoundError(
            "DAT script not found. Pass dat_script_path or set TML_CTP_DAT_SCRIPT "
            "or place dat_scripts/DicomAnonymizer_Whitelist_extended.script in the repo."
        )
    rules = parse_dat_script(script)
    changed = False
    for elem in ds.iterall():
        if sanitize_morpho_ob_element(elem, rules, ds):
            changed = True
    _sanitize_diagnosis_private_tag(ds)
    return changed


def _sanitize_diagnosis_private_tag(ds: pydicom.Dataset) -> None:
    """Clear Siemens LO private values like ``DIAGNOSIS:`` (syngo job id) when present."""
    for elem in list(ds):
        if elem.tag.group != 0x0021 or elem.VR != "LO":
            continue
        val = elem.value
        if isinstance(val, str) and val.startswith("DIAGNOSIS:"):
            elem.value = ""


def iter_dicom_paths(root: str) -> Tuple[str, ...]:
    """Yield file paths under root (recursive)."""
    paths = []
    for dirpath, _, files in os.walk(root):
        for fn in files:
            paths.append(os.path.join(dirpath, fn))
    return tuple(paths)


def sanitize_file(path: str, dat_script_path: Optional[str]) -> bool:
    """Read DICOM, sanitize Morpho OB, save if modified. Returns True if dataset changed."""
    ds = pydicom.dcmread(path)
    changed = sanitize_morphobox_dataset(ds, dat_script_path=dat_script_path)
    if changed:
        ds.save_as(path, write_like_original=False)
    return changed


def get_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=(
            "Rewrite MorphoBox MorphoResults XML inside private OB tags so values "
            "match the TML-CTP DAT script applied to the surrounding dataset. "
            "Intended to run after CTP anonymization."
        )
    )
    p.add_argument(
        "-i",
        "--input",
        required=True,
        help="DICOM file or directory (recursive if directory).",
    )
    return p


def main() -> None:
    args = get_parser().parse_args()
    script_path = args.dat_script or find_default_dat_script()
    target = os.path.abspath(args.input)
    if os.path.isfile(target):
        changed = sanitize_file(target, script_path)
        print(f"{target}: {'updated' if changed else 'unchanged'}")
        return
    if not os.path.isdir(target):
        raise SystemExit(f"Not a file or directory: {target}")
    n_changed = 0
    for fp in iter_dicom_paths(target):
        try:
            if sanitize_file(fp, script_path):
                n_changed += 1
                print(f"updated: {fp}")
        except Exception as ex:
            print(f"skip {fp}: {ex}")
    print(f"Done. Files updated: {n_changed}")


if __name__ == "__main__":
    main()
