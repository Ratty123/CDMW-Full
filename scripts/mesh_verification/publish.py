"""Publish verified folders on the same volume without merging existing output."""
from pathlib import Path
import time


def publish_folder(source: Path, destination: Path) -> None:
    # Windows readers can briefly lock a newly written asset against rename.
    # Stick to atomic rename even on retry. Do not copy over a partial folder.
    for delay in (0.03, 0.08, 0.2, 0.5, None):
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        try:
            source.rename(destination)
            return
        except PermissionError as exc:
            if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)
