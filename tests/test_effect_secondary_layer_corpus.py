"""Every shipped `.paem` emitter, read by the Visual Effects secondary layer matcher.

Opt-in (`-m real_game`): reads the installed game's archives read-only. Proves the
matcher finds the real shipped dissolve, Fresnel, distortion and ramp inputs, not
only the synthetic names its unit tests use. The floors sit just under the counts
measured on 2026-11-25 (560 emitters: 88 alpha-test dissolves, 27 Fresnel fades,
206 self distortions, 152 temperature ramps), so a patch that renames them fails.
"""

from __future__ import annotations

import collections
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.real_game


@pytest.fixture(scope="module")
def counts():
    from cdmw.core.effect_binary import decode_effect_binary
    from cdmw.core.effect_edit import emitter_layout_of
    from cdmw.services import effect_preview_model as model
    from cdmw.services.effect_secondary_layer import secondary_layer
    from tests.test_patch_rename_guards import _Game
    from tools.placement_studio import corpus

    root = Path(os.environ.get("CDMW_GAME_ROOT") or corpus.game_root())
    if not root.is_dir():
        pytest.skip("needs the installed game")
    game = _Game(root)
    tally = collections.Counter()
    for path, entry in sorted(game.by_path.items()):
        if not path.endswith(".paem"):
            continue
        document = decode_effect_binary(game.read_entry(entry))
        material = model._shader_material([model._Source(document.root, emitter_layout_of(document))])
        secondary, _unmodelled = secondary_layer(material)
        tally["files"] += 1
        tally.update(key for key in secondary if key != "dissolve_edge")
        if isinstance(secondary.get("dissolve"), list):
            tally["dissolve_curve"] += 1
    return tally


def test_the_corpus_is_read(counts):
    assert counts["files"] >= 500


def test_real_dissolve_fresnel_ramp_and_distortion_match(counts):
    assert counts["dissolve"] >= 80 and counts["dissolve_source"] == counts["dissolve"], counts
    assert counts["dissolve_curve"] >= 60, "most shipped dissolves change over life"
    assert counts["fresnel_power"] >= 20, counts
    assert counts["ramp"] >= 140, counts
    assert counts["distortion"] >= 180, counts
    assert counts["texture"] >= 200, counts
