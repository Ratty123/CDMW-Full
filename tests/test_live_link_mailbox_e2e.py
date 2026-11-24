"""Python <-> C++ Live Link: CDMW's real sender against Crimson Live Edit's real service.

The other side is ``crimson_live_link_host.exe`` from a Crimson Live Edit build beside this CDMW
(or ``CRIMSON_LIVE_LINK_HOST``): Live Edit's own protocol, folder, thread and dispatcher with a
scripted host instead of the game. Synthetic mailbox proof only: it never shows that a preview
looks right in the game. Skipped when no such build is present.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from cdmw.domain.live_link import protocol as P
from cdmw.services import live_link_service as S

REPO = Path(__file__).resolve().parents[1]


def _host_exe() -> Path | None:
    override = os.environ.get("CRIMSON_LIVE_LINK_HOST", "").strip()
    if override:
        return Path(override) if Path(override).is_file() else None
    for parent in REPO.parents:
        root = parent / "Crimson Live Edit" / ".work" / "builds"
        if not root.is_dir():
            continue
        found = sorted(root.glob("*/.build/Release/crimson_live_link_host.exe")) + \
            sorted(root.glob("*/*/.build/Release/crimson_live_link_host.exe"))
        if found:
            return max(found, key=lambda path: path.stat().st_mtime)
    return None


HOST = _host_exe()
pytestmark = pytest.mark.skipif(HOST is None, reason="No Crimson Live Edit build with crimson_live_link_host.exe beside CDMW.")


class LiveEdit:
    def __init__(self, tmp_path: Path) -> None:
        self.game = tmp_path / "game"
        (self.game / "bin64").mkdir(parents=True)
        (self.game / "bin64" / "CrimsonLiveEdit.asi").write_bytes(b"MZ")
        (self.game / "bin64" / "CrimsonLiveEdit.ini").write_text("[CrimsonLiveEdit]\nLiveLink=1\n", encoding="utf-8")
        # A short folder, as a real %LOCALAPPDATA% is: a deep pytest base would break the 150-character rule.
        import tempfile

        self._short = Path(tempfile.mkdtemp(prefix="ll"))
        self.mailbox = self._short / "ll"
        self.control = tmp_path / "control"
        self.control.mkdir()
        self.process = subprocess.Popen([str(HOST), str(self.mailbox), str(self.control), "60"],
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.request = S.LiveLinkRequest(game_root=str(self.game), mailbox_root=str(self.mailbox), app_version="test")
        assert self.wait(lambda: self.snapshot().connected), self.snapshot()

    def snapshot(self) -> S.LiveLinkSnapshot:
        return S.probe(self.request)

    def scenario(self, *words: str) -> None:
        (self.control / "scenario.txt").write_text("\n".join(words), encoding="utf-8")
        time.sleep(0.3)

    def admitted(self, count: int | None = None) -> list[str]:
        """What Live Edit admitted ("op id" pairs); the host appends them every 50 ms, so wait for ``count``."""

        log = self.control / "admitted.log"

        def read() -> list[str]:
            return log.read_text(encoding="utf-8").split() if log.exists() else []

        if count is not None:
            self.wait(lambda: len(read()) >= 2 * count, timeout=3)
        return read()

    def preview(self, spec: S.PreviewSpec, **kwargs) -> S.PreviewOutcome:
        return S.run_preview(self.request, self.snapshot(), spec, **kwargs)

    @staticmethod
    def wait(condition, timeout: float = 8.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.05)
        return condition()

    def close(self) -> None:
        (self.control / "stop").write_text("", encoding="utf-8")
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)

    def remove(self) -> None:
        import shutil

        shutil.rmtree(self._short, ignore_errors=True)


@pytest.fixture
def live_edit(tmp_path):
    host = LiveEdit(tmp_path)
    try:
        yield host
    finally:
        host.close()
        host.remove()


def _glb(work: Path, _stop) -> list:
    return [("model.glb", b"glTF\x02\x00\x00\x00")]


def test_every_tier_one_preview_is_admitted_once_and_answered(live_edit) -> None:
    snapshot = live_edit.snapshot()
    assert set(snapshot.ops) == set(P.OPS)
    specs = [
        S.PreviewSpec("clear"), S.PreviewSpec("original", {"instance": "focused"}),
        S.PreviewSpec("material", {"part": 0, "transparency": 2, "part_coverage": 0.5}),
        S.PreviewSpec("placement", {"profile": 1, "position": [0, 0.05, 0], "scale": 1.1}),
        S.PreviewSpec("draw", {"weapon": "current"}), S.PreviewSpec("stow", {"weapon": "current"}),
        S.PreviewSpec("test_field", {"back": False}),
        S.PreviewSpec("import", {}, stage="model", prepare=_glb),
        S.PreviewSpec("import", {}, stage="mod", prepare=lambda work, stop: [
            ("character/model/weapon/sword_0039.pac_xml", b"<x/>"), ("character/texture/sword_0039_d.dds", b"DDS ")]),
        S.PreviewSpec("effect_apply", {"stem": "fx_fire", "layer_id": "ab" * 16}),
        S.PreviewSpec("speed_live", {"path": "actionchart/player/run.paac", "factors": {"character/action/player/run_f.paa": 1.5}, "rate_factor": 1.5}),
    ]
    for spec in specs:
        outcome = live_edit.preview(spec)
        assert outcome.accepted, (spec.op, outcome)
    admitted = live_edit.admitted(len(specs))
    assert [line for line in admitted[0::2]] == [spec.op for spec in specs]
    assert len(set(admitted[1::2])) == len(specs)  # Each command id once.
    staged = sorted((live_edit.mailbox / "staging").iterdir())
    manifests = [path for path in staged if (path / "manifest.json").is_file()]
    assert len(manifests) == 1 and (manifests[0] / "files" / "character" / "texture" / "sword_0039_d.dds").is_file()


def test_private_driver_operations_are_unreachable(live_edit) -> None:
    snapshot = live_edit.snapshot()
    for op in ("teleport", "spawn_target", "recover", "chart_poke", "chart_patch", "focus", "click", "export"):
        command = S.build_command(snapshot, "clear", {})
        command["op"] = op  # Written raw: CDMW's own sender refuses to build these.
        assert S.run_preview(live_edit.request, snapshot, S.PreviewSpec(op)).code == "not_ready"
        S.submit_command(live_edit.mailbox, command)
        answer = S.await_response(live_edit.mailbox, command["id"], snapshot.token, timeout_s=5)
        assert answer["code"] == "unknown_op", (op, answer)
    assert live_edit.admitted() == []


@pytest.mark.parametrize("state, code", [("paused", "paused"), ("busy", "busy"), ("lease_held", "lease_held"),
                                         ("not_ready", "not_ready")])
def test_paused_busy_and_lease_held_refuse_plainly(live_edit, state, code) -> None:
    live_edit.scenario(state)
    outcome = live_edit.preview(S.PreviewSpec("clear"))
    assert outcome.code == code and not outcome.accepted and outcome.reason


def test_a_late_answer_is_never_followed_by_a_second_send(live_edit) -> None:
    live_edit.scenario("hang:speed_live")
    spec = S.PreviewSpec("speed_live", {"path": "a/b.paac", "factors": {"a/b.paa": 2.0}, "rate_factor": 2.0})
    outcome = live_edit.preview(spec, timeout_s=0.4)
    assert outcome.timed_out and outcome.code == "unknown" and "does not send it again" in outcome.reason
    command_id = outcome.command_id
    # Live Edit gives up on its own (failed, never replayed); CDMW wrote the command exactly once.
    answer = S.await_response(live_edit.mailbox, command_id, live_edit.snapshot().token, timeout_s=8)
    assert answer["code"] == "failed" and answer["automatic_replay"] is False
    time.sleep(0.5)
    assert live_edit.admitted(1) == ["speed_live", command_id]
    assert sorted(path.stem for path in (live_edit.mailbox / "consumed").iterdir()) == [command_id]


def test_stale_session_token_and_build_fences_hold(live_edit) -> None:
    snapshot = live_edit.snapshot()
    for change, code in (({"token": "f" * 32}, "token_mismatch"), ({"session_epoch": "1"}, "session_mismatch"),
                         ({"deadline_tick": 1}, "expired"), ({"build": {"paver": "ffff", "exe_size": 1}}, "build_mismatch")):
        command = dict(S.build_command(snapshot, "clear", {}), **change)
        S.submit_command(live_edit.mailbox, command)
        answer = S.await_response(live_edit.mailbox, command["id"], snapshot.token, timeout_s=5)
        assert answer["code"] == code, change
    assert live_edit.admitted() == []


def test_the_150_character_rule_stops_a_long_staged_path_before_sending(live_edit) -> None:
    spec = S.PreviewSpec("import", {}, stage="model", prepare=lambda work, stop: [("m" * 150 + ".glb", b"glTF")])
    with pytest.raises(ValueError, match="150"):
        live_edit.preview(spec)
    assert not list((live_edit.mailbox / "inbox").iterdir()) and live_edit.admitted() == []


def test_clear_after_a_preview_and_live_edit_closing(live_edit) -> None:
    assert live_edit.preview(S.PreviewSpec("import", {}, stage="model", prepare=_glb)).accepted
    assert live_edit.preview(S.PreviewSpec("clear")).accepted
    live_edit.close()
    assert live_edit.wait(lambda: live_edit.snapshot().state == "waiting", timeout=6)
    assert live_edit.preview(S.PreviewSpec("clear")).code == "not_ready"


def test_a_promoted_record_goes_back_to_live_edit_as_ordinary_previews(live_edit) -> None:
    from cdmw.domain.live_link.promotion import from_live, parse_document, preview_commands

    snapshot = live_edit.snapshot()
    tweaks = {"placement": {"profile": 1, "position": [0, 0.2, 0], "degrees": [0, 45, 0], "scale": 1.1},
              "material": {"smoothness": 0.5, "metallic": 0.2},
              "transparency": {"modes": [0, 2]}}
    record = parse_document(from_live(snapshot.focused, tweaks, build=snapshot.status["build"]).dumps())
    commands, _kept = preview_commands(record)
    for op, args in commands:
        outcome = live_edit.preview(S.PreviewSpec(op, args))
        assert outcome.accepted, (op, args, outcome)
    assert live_edit.admitted(3)[0::2] == ["placement", "material", "material"]


def test_a_record_with_effect_stem_and_clip_speeds_goes_back_as_ordinary_previews(live_edit) -> None:
    from cdmw.domain.live_link.promotion import from_live, parse_document, preview_commands

    snapshot = live_edit.snapshot()
    tweaks = {"effect": {"enabled": True, "id": "ab" * 16, "reference": "fx_fire.level.effect", "stem": "fx_fire",
                         "position": [0, 0, 0], "degrees": [0, 0, 0], "scale": 1},
              "speed": {"path": "actionchart/player/run.paac", "chart": "upperaction/1_pc/1_phm/run", "rate_factor": 1.25,
                        "factors": {"character/action/player/run_f.paa": 1.5, "character/action/player/walk_f.paa": 0.8}}}
    record = parse_document(from_live(snapshot.focused, tweaks, build=snapshot.status["build"]).dumps())
    commands, kept_only = preview_commands(record)
    assert [op for op, _args in commands] == ["effect_apply", "speed_live"] and kept_only == ()
    for op, args in commands:
        outcome = live_edit.preview(S.PreviewSpec(op, args))
        assert outcome.accepted, (op, args, outcome)
    assert live_edit.admitted(2)[0::2] == ["effect_apply", "speed_live"]
