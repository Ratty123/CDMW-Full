"""`live_link_v1`: the shared verdict cases, the published schema and the writers' round trip.

Crimson Live Edit's C++ reader runs the same cases (its tests/live_link/cases.json is a
byte-identical copy); a pinned digest makes any change to the cases a deliberate one in both
repositories.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from cdmw.domain.live_link import protocol as P

REPO = Path(__file__).resolve().parents[1]
CASES = REPO / "tests" / "fixtures" / "live_link_v1" / "cases.json"
SCHEMA = REPO / "schemas" / "live_link_v1.json"
#: sha256 of cases.json. Crimson Live Edit's tests/live_link/live_link_tests.cpp pins the same.
CASES_SHA256 = "a2e210e84eca60e16b4e37326306795893b91f42d7ccc724d79028f81d16007b"


def _cases():
    return json.loads(CASES.read_text(encoding="utf-8"))["cases"]


def _raw(case) -> bytes:
    return bytes.fromhex(case["hex"]) if "hex" in case else case["text"].encode("utf-8")


@pytest.mark.parametrize("case", _cases(), ids=lambda case: case["name"])
def test_every_shared_case_gets_its_verdict(case) -> None:
    verdict = P.validate(case["kind"], _raw(case), case["context"])
    assert verdict.code == case["expect"], verdict.message


def test_the_cases_cover_every_refusal_the_plan_names_and_are_pinned() -> None:
    cases = _cases()
    codes = {case["expect"] for case in cases}
    assert {"token_mismatch", "stale", "path_refused", "unknown_op", "build_mismatch", "malformed", "expired",
            "session_mismatch", "oversize", "unknown_field", "missing_field", "wrong_format"} <= codes
    driver_ops = {case["name"].rsplit(" ", 1)[-1] for case in cases if case["name"].startswith("command driver op ")}
    assert {"teleport", "spawn_target", "recover", "chart_poke", "chart_patch"} <= driver_ops
    assert not driver_ops & set(P.OPS)
    assert hashlib.sha256(CASES.read_bytes()).hexdigest() == CASES_SHA256


def _live_edit_copy() -> Path | None:
    for parent in REPO.parents:
        candidate = parent / "Crimson Live Edit" / "tests" / "live_link" / "cases.json"
        if candidate.is_file():
            return candidate
    return None


def test_crimson_live_edit_carries_the_same_cases_when_it_is_beside_cdmw() -> None:
    copy = _live_edit_copy()
    if copy is None:
        pytest.skip("No Crimson Live Edit checkout beside this CDMW.")
    assert copy.read_bytes() == CASES.read_bytes()


def test_the_published_schema_names_the_runtime_contract() -> None:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    defs = schema["$defs"]
    assert schema["title"] == P.FORMAT and schema["x-max-bytes"] == P.MAX_BYTES
    assert defs["op"]["enum"] == list(P.OPS)
    assert defs["response"]["properties"]["code"]["enum"] == list(P.RESPONSE_CODES)
    assert defs["handoff"]["properties"]["target"]["enum"] == list(P.HANDOFF_TARGETS)
    assert list(defs["tweaks"]["properties"]) == list(P.TWEAK_KINDS)
    for kind, keys in (("status", P.STATUS_KEYS), ("client", P.CLIENT_KEYS), ("command", P.COMMAND_KEYS),
                       ("response", P.RESPONSE_KEYS), ("handoff", P.HANDOFF_KEYS)):
        assert defs[kind]["required"] == list(keys) and defs[kind]["additionalProperties"] is False
        assert defs[kind]["properties"]["format"] == {"const": P.FORMAT}
    assert defs["item"]["required"] == list(P.ITEM_KEYS)
    for op, spec in P.ARGS.items():
        args = defs[f"args_{op}"]
        assert list(args["properties"]) == list(spec), op
        assert args["required"] == [name for name, (_, need) in spec.items() if need], op
        assert args["additionalProperties"] is False
    assert defs["resource_path"]["maxLength"] == P.MAX_RESOURCE_PATH == 150
    assert defs["response"]["properties"]["automatic_replay"] == {"const": False}
    # No private acceptance-driver operation is part of the contract.
    assert not {"teleport", "spawn_target", "recover", "chart_poke", "chart_patch", "focus", "click"} & set(defs["op"]["enum"])


def test_documents_cdmw_builds_round_trip_through_the_reader() -> None:
    token, epoch = "0123456789abcdef0123456789abcdef", "77"
    command = {"format": P.FORMAT, "kind": "command", "id": "00112233445566778899aabbccddeeff", "token": token,
               "session_epoch": epoch, "op": "placement", "deadline_tick": 1500, "source_hash": "",
               "build": {"paver": "0a0b", "exe_size": 9}, "args": {"profile": 1, "scale": 1.25, "degrees": [0, 90.5, 0]}}
    verdict = P.check("command", command, {"token": token, "session_epoch": epoch, "tick": 1000,
                                            "build": {"paver": "0a0b", "exe_size": 9}})
    assert verdict.ok, verdict.message
    assert P.loads_strict(P.dumps(command), limit=P.MAX_BYTES["command"]) == command
    assert P.check("command", dict(command, args={"profile": 1, "scale": float("nan")})).code == "malformed"


@pytest.mark.parametrize("path, problem", [
    ("C:\\LL\\staging\\a\\model.glb", ""),
    ("C:\\LL\\staging\\" + "a" * 140 + ".glb", "150"),
    ("C:\\LL\\staging\\modèle.glb", "ASCII"),
    ("C:\\LL\\staging\\..\\x.glb", "'..'"),
    ("staging\\x.glb", "absolute"),
    ("C:\\LL\\elsewhere\\x.glb", "staging folder"),
])
def test_staged_paths_follow_the_games_150_character_rule(path, problem) -> None:
    found = P.resource_path_problem(path, "C:\\LL\\staging")
    assert (problem in found) if problem else found == ""
