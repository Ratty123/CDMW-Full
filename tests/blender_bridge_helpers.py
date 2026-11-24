"""Shared fixtures for the Blender Bridge T1/T2/T3 tests."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
ADDON_PARENT = REPO / "cdmw" / "blender_addon"
DRIVER = Path(__file__).with_name("blender_bridge_driver.py")


def blender_executable() -> str:
    executable = os.environ.get("CDMW_TEST_BLENDER_EXE", "")
    if not executable:
        pytest.skip("CDMW_TEST_BLENDER_EXE is not set")
    assert Path(executable).is_file(), executable
    return executable


def run_driver(root: Path, package_json: Path | None, actions, *, link_id: str = "Test-00000000", timeout: int = 120,
               expect_ok: bool = True, link_root: Path | None = None) -> dict:
    root.mkdir(parents=True, exist_ok=True)
    job = root / "job.json"
    report = root / "report.json"
    job.write_text(json.dumps({"addon_parent": str(ADDON_PARENT), "package": str(package_json or ""),
                               "actions": list(actions), "report": str(report), "link_id": link_id,
                               "link_root": str(link_root or "")}))
    run = subprocess.run([blender_executable(), "--background", "--factory-startup", "--python-exit-code", "31",
                          "--python", str(DRIVER), "--", str(job)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                         check=False)
    (root / "blender.log").write_text(run.stdout + run.stderr, encoding="utf-8")
    facts = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else {}
    if expect_ok:
        assert run.returncode == 0 and facts.get("ok"), facts.get("error") or (run.stdout + run.stderr)[-3000:]
    return facts


def bridge_package(root: Path, mesh, *, asset_id: str = "asset", stem: str = "source", original_data=None,
                   part_facts=None, generation: int = 1):
    """Export `mesh` as CDMW does for the bridge; return (package.json path, private folder, prepared)."""

    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.services.blender_bridge.package import pac_part_facts, prepare_asset_glb, write_package

    export_dir = root / "cdmw-export"
    files = export_glb(mesh, str(export_dir), asset_id)
    glb = Path(files[0])
    facts = part_facts if part_facts is not None else pac_part_facts(mesh, original_data)
    prepared = prepare_asset_glb(glb.read_bytes(), asset_id=asset_id, stem=stem, part_facts=facts)
    link, private = root / "link", root / "private"
    write_package(link, private, generation, [prepared], sidecars={asset_id: Path(str(glb) + ".meta.json")})
    return link / "packages" / f"{generation:04d}" / "package.json", private / "packages" / f"{generation:04d}", prepared


def companion_return(private: Path, asset_id: str, returned: Path) -> Path:
    """Place CDMW's private companion beside a returned GLB, as the return route does."""

    target = Path(str(returned) + ".meta.json")
    target.write_bytes((private / f"{asset_id}.glb.meta.json").read_bytes())
    return target


def publish_link(workspace: Path, mesh, *, asset_id: str = "asset", stem: str = "source", original_data=None,
                 part_facts=None, mesh_revision: int = 0, extras=None):
    """A CDMW link that has published one package, as Edit in Blender does before Blender joins."""

    from cdmw.modding.mesh_glb_interchange import export_glb
    from cdmw.services.blender_bridge.link import CdmwLink
    from cdmw.services.blender_bridge.package import pac_part_facts, prepare_asset_glb, write_package

    link = CdmwLink(workspace, stem, alive=lambda pid: True)
    link.begin_export()
    export_dir = link.private_root / "export"
    glb = Path(export_glb(mesh, str(export_dir), asset_id)[0])
    facts = part_facts if part_facts is not None else pac_part_facts(mesh, original_data)
    prepared = prepare_asset_glb(glb.read_bytes(), asset_id=asset_id, stem=stem, part_facts=facts)
    generation = link.next_generation()
    body = write_package(link.root, link.private_root, generation, [prepared],
                         sidecars={asset_id: Path(str(glb) + ".meta.json")},
                         extras={"mesh_revision": mesh_revision, **dict(extras or {})})
    link.mark_attach()
    link.publish_package(body, link.load_package_json(generation), mesh_revision=mesh_revision)
    return link, prepared


# -- a fake Blender peer for T1 ----------------------------------------------------

def move_glb_vertex(data: bytes, mesh_name: str, vertex: int, delta) -> bytes:
    """Return `data` with one POSITION row of `mesh_name` moved by `delta` (glTF axes)."""

    import struct as _struct

    from cdmw.blender_addon.cdmw_blender_bridge.core import glb_verify

    document, binary = glb_verify.parse_glb(data)
    mesh = next(m for m in document["meshes"] if m["name"] == mesh_name)
    accessor = document["accessors"][mesh["primitives"][0]["attributes"]["POSITION"]]
    view = document["bufferViews"][accessor["bufferView"]]
    stride = view.get("byteStride") or 12
    offset = view.get("byteOffset", 0) + accessor.get("byteOffset", 0) + vertex * stride
    json_length = _struct.unpack_from("<I", data, 12)[0]
    absolute = 20 + json_length + 8 + offset
    out = bytearray(data)
    values = _struct.unpack_from("<3f", out, absolute)
    _struct.pack_into("<3f", out, absolute, *(v + d for v, d in zip(values, delta)))
    # Keep the accessor bounds honest so the GLB stays valid glTF.
    from cdmw.services.blender_bridge.package import rewrite_glb_json

    moved = bytes(out)

    def widen(doc):
        acc = doc["accessors"][mesh["primitives"][0]["attributes"]["POSITION"]]
        new = [v + d for v, d in zip(values, delta)]
        if "min" in acc:
            acc["min"] = [min(a, b) for a, b in zip(acc["min"], new)]
            acc["max"] = [max(a, b) for a, b in zip(acc["max"], new)]

    return rewrite_glb_json(moved, widen)


class FakeBlender:
    """Speaks the Blender side of protocol v1 with the shared core, without Blender."""

    def __init__(self, link_root: Path, link_id: str, *, pid: int = 4242) -> None:
        from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox, protocol

        self.root = Path(link_root)
        self.link_id = link_id
        self.pid = pid
        self.mailbox = mailbox.Mailbox(self.root, link_id, outbox=protocol.TO_CDMW, inbox=protocol.TO_BLENDER)
        self.inbox: list[dict] = []
        self.package: dict = {}
        self.generation = 0

    def heartbeat(self, now=None) -> None:
        from cdmw.blender_addon.cdmw_blender_bridge.core import mailbox

        mailbox.write_heartbeat(self.root, "blender", pid=self.pid, now=now)

    def hello(self, *, missing=(), now=None) -> None:
        self.mailbox.send("hello", {"blender": "5.1.1", "version": [5, 1, 1], "pid": self.pid,
                                    "missing_options": list(missing), "capabilities": ["edit_v1"], "version_note": ""})
        self.heartbeat(now)

    def receive(self) -> list[dict]:
        import json as _json

        from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

        got = self.mailbox.receive()
        self.inbox.extend(got)
        for message in got:
            if message["type"] == "package_ready" and not message["body"].get("error"):
                refs = {r["role"]: r for r in message["body"]["files"] if r["role"] == "package"}
                self.package = _json.loads(protocol.resolve_payload(self.root, refs["package"]).read_text())
                self.generation = int(self.package["generation"])
                self.assets = {r["asset_id"]: protocol.resolve_payload(self.root, r)
                               for r in message["body"]["files"] if r["role"] == "asset"}
        return got

    def results(self) -> list[dict]:
        return [m["body"] for m in self.inbox if m["type"] == "return_result"]

    def send_glb(self, data: bytes, *, route: str = "edit", asset_id: str = "asset", generation=None, **extra) -> dict:
        from cdmw.blender_addon.cdmw_blender_bridge.core import protocol

        folder = self.root / "returns" / f"{self.mailbox.last_sent + 1:06d}"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{asset_id}.glb"
        target.write_bytes(data)
        ref = protocol.file_ref(self.root, target, role="asset", asset_id=asset_id)
        return self.mailbox.send("return_ready", {"route": route, "files": [ref],
                                                  "generation": self.generation if generation is None else generation,
                                                  "checks": {"blocking_codes": [], "findings": []}, **extra})

    def original_glb(self, asset_id: str = "asset") -> bytes:
        return Path(self.assets[asset_id]).read_bytes()


def start_driver(root: Path, actions, *, link_root: Path, link_id: str):
    """Run the driver without waiting, for tests where CDMW must answer while Blender runs."""

    root.mkdir(parents=True, exist_ok=True)
    job = root / "job.json"
    report = root / "report.json"
    job.write_text(json.dumps({"addon_parent": str(ADDON_PARENT), "package": "", "actions": list(actions),
                               "report": str(report), "link_id": link_id, "link_root": str(link_root)}))
    process = subprocess.Popen([blender_executable(), "--background", "--factory-startup", "--python-exit-code", "31",
                                "--python", str(DRIVER), "--", str(job)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return process, report
