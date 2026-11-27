"""Command-palette entry for opening local loose mesh files."""

from __future__ import annotations

from cdmw.ui.commands.registry import Command, CommandRegistry, command_registry

COMMAND_ID = "mesh_editor.open_local_mesh"
CONTEXT = "shell"
LABEL = "Open Local Mesh..."
BUSY_REASON = "Wait for the current task to finish."


def install_local_mesh_commands(shell: object) -> CommandRegistry | None:
    """Register ``mesh_editor.open_local_mesh`` in the shared command registry."""

    registry = command_registry()
    if registry is None:
        return None

    def reason() -> str:
        if getattr(shell, "_shell_busy", False):
            return BUSY_REASON
        return ""

    def run() -> None:
        opener = getattr(shell, "_open_local_mesh_editor_file", None)
        if callable(opener):
            opener()

    registry.register(
        Command(
            COMMAND_ID,
            LABEL,
            CONTEXT,
            run,
            reason,
            keywords=("open", "local", "loose", "pac", "pam", "pamlod", "file", "disk", "glb"),
            effect="read",
        ),
        replace=True,
    )
    return registry


__all__ = ["COMMAND_ID", "CONTEXT", "LABEL", "install_local_mesh_commands"]
