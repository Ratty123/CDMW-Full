from __future__ import annotations

import argparse
from typing import Optional, Sequence


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Crimson Desert Mod Workbench")
    parser.add_argument("--cli", action="store_true", help="Run the command-line workflow using the top-level defaults.")
    parser.add_argument("--gui", action="store_true", help="Force the GUI workflow.")
    parser.add_argument("--automation", action="store_true", help=argparse.SUPPRESS)
    # Started by an AI client (Claude, Codex CLI ...): MCP on stdin and stdout, relayed to the open app.
    parser.add_argument("--mcp-bridge", action="store_true", help=argparse.SUPPRESS)
    # Silent headless CDMW engine launched automatically by the Blender add-on when CDMW GUI is closed.
    parser.add_argument("--bridge-daemon", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--bridge-workspace", default="", help=argparse.SUPPRESS)
    parser.add_argument("--bridge-game-root", default="", help=argparse.SUPPRESS)
    parser.add_argument("--bridge-idle-seconds", type=float, default=15.0, help=argparse.SUPPRESS)
    parser.add_argument("--bridge-parent-pid", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--isolated-renderer-host", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--backend", default="d3d11", choices=("d3d11", "vulkan"), help=argparse.SUPPRESS)
    parser.add_argument("--preview-package", default="", help=argparse.SUPPRESS)
    parser.add_argument("--status-file", default="", help=argparse.SUPPRESS)
    parser.add_argument("--theme-background", default="", help=argparse.SUPPRESS)
    parser.add_argument("--theme-text", default="", help=argparse.SUPPRESS)
    parser.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--startup-splash-host", default="", help=argparse.SUPPRESS)
    parser.add_argument("--parent-pid", type=int, default=0, help=argparse.SUPPRESS)
    parser.add_argument("--model-library-preview-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--effect-catalogue-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--motion-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--archive-verification-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--dmm-send-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--input", default="", help=argparse.SUPPRESS)
    parser.add_argument("--output", default="", help=argparse.SUPPRESS)
    return parser


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    return build_argument_parser().parse_args(argv)
