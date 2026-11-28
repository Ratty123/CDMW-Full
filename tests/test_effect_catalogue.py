"""The effect catalogue: facts from a decoded effect, search, and the on-disk cache."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cdmw.core.effect_binary import decode_effect_binary
from cdmw.services.effect_catalogue import (
    CATALOGUE_SCHEMA,
    EffectCatalogue,
    EffectFacts,
    effect_facts_from_document,
    load_effect_catalogue,
    save_effect_catalogue,
)

FIXTURE = Path(__file__).parent / "fixtures" / "effects" / "fx_hit_common_fire_attach_a_loop.pae"


class EffectFactsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.facts = effect_facts_from_document("fx_hit_common_fire_attach_a_loop", decode_effect_binary(FIXTURE.read_bytes()))

    def test_schema_cache_is_content_keyed_and_metadata_matches_full_walk(self):
        from cdmw.core import prefab_binary
        from cdmw.services.effect_catalogue_dependencies import describe
        data = FIXTURE.read_bytes()
        full = decode_effect_binary(data)
        first = decode_effect_binary(data, metadata_only=True)
        second = decode_effect_binary(data, metadata_only=True)
        self.assertIs(first.types, second.types)
        self.assertEqual(first.strings(), full.strings())
        self.assertEqual(first.resources(), full.resources())
        self.assertEqual(first.emitter_names(), full.emitter_names())
        self.assertEqual(describe(first), describe(full))
        offset = first.container_offset + first.types[0].offset + 4
        changed = data[:offset] + b"Z" + data[offset+1:]
        altered = decode_effect_binary(changed, metadata_only=True)
        self.assertIsNot(altered.types, first.types)
        self.assertTrue(altered.root_type.startswith("Z"))
        invalid = data[:offset] + b"_" + data[offset+1:]
        with self.assertRaises(ValueError):
            decode_effect_binary(invalid, metadata_only=True)
        self.assertLessEqual(len(prefab_binary._TYPE_CACHE), 32)
        self.assertTrue(all(len(key[2]) <= 256 * 1024 for key in prefab_binary._TYPE_CACHE))

    def test_facts_come_from_the_binary(self) -> None:
        self.assertEqual(self.facts.name, "fx/materialfx/fx_hit_common_fire_attach_a_loop")
        self.assertEqual(self.facts.emitters, ("emitter/cdem_last_fire_circle_trail_001a", "emitter/cdem_material_firefly_alpha_uberstandard"))
        self.assertEqual(self.facts.textures, ("effect/vectorfield/pafx_vector_chaos_01a.dds",))
        self.assertEqual(self.facts.meshes, ())
        self.assertEqual(tuple(round(v, 2) for v in self.facts.size), (2.5, 2.53, 2.64))
        self.assertTrue(self.facts.infinite_emitter, "an emitter with loop count -1 loops")
        self.assertTrue(self.facts.loops)
        self.assertEqual(self.facts.walk_note, "")
        self.assertGreater(self.facts.byte_length, 20000)

    def test_metadata_decode_preserves_catalogue_facts_with_fewer_value_objects(self) -> None:
        for path in sorted(FIXTURE.parent.iterdir()):
            if path.suffix not in {".pae", ".paem"}:
                continue
            with self.subTest(fixture=path.name):
                data = path.read_bytes()
                complete = decode_effect_binary(data)
                metadata = decode_effect_binary(data, metadata_only=True)
                self.assertEqual(
                    effect_facts_from_document(path.stem, complete),
                    effect_facts_from_document(path.stem, metadata),
                )
                self.assertEqual(complete.walk_complete, metadata.walk_complete)
                self.assertEqual(complete.walk_note, metadata.walk_note)
                retained = tuple(metadata.root.all_values())
                self.assertLess(len(retained), len(tuple(complete.root.all_values())) // 2)
                original = frozenset(complete.root.all_values())
                self.assertTrue(all(value in original for value in retained))

    def test_metadata_decode_keeps_binary_validation_failures(self) -> None:
        import struct

        data = bytearray(FIXTURE.read_bytes())
        decoded = decode_effect_binary(data)
        for position, changed in (
            (decoded.blob_offset, struct.pack("<H", 0)),
            (decoded.blob_offset + decoded.blob_length - 4, struct.pack("<I", 0xFFFFFFFF)),
        ):
            with self.subTest(position=position):
                broken = bytearray(data)
                broken[position:position + len(changed)] = changed
                complete = decode_effect_binary(broken)
                metadata = decode_effect_binary(broken, metadata_only=True)
                self.assertFalse(complete.walk_complete)
                self.assertEqual(complete.walk_note, metadata.walk_note)
                self.assertEqual(effect_facts_from_document("broken", complete), effect_facts_from_document("broken", metadata))

    def test_search_matches_every_word_over_stem_emitters_and_textures(self) -> None:
        self.assertTrue(self.facts.matches(""))
        self.assertTrue(self.facts.matches("fire attach"))
        self.assertTrue(self.facts.matches("firefly"))
        self.assertTrue(self.facts.matches("vector_chaos"))
        self.assertTrue(self.facts.matches("FIRE Circle"))
        self.assertFalse(self.facts.matches("fire lightning"))
        catalogue = EffectCatalogue(facts={self.facts.stem: self.facts})
        self.assertEqual([item.stem for item in catalogue.search("ember")], [])
        self.assertEqual([item.stem for item in catalogue.search("circle")], [self.facts.stem])
        many = EffectCatalogue(facts={f"fx_{index:04d}": self.facts for index in range(400)})
        self.assertEqual(len(many.search()), 300)
        self.assertEqual(len(many.search(limit=None)), 400)
        self.assertIs(catalogue.get(self.facts.stem), self.facts)
        self.assertIsNone(catalogue.get("nothing"))


class CatalogueCacheTests(unittest.TestCase):
    def test_old_decoder_results_are_not_reused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "effects.json"
            path.write_text('{"schema": 3, "signature": "old", "effects": []}', encoding="utf-8")
            self.assertIsNone(load_effect_catalogue(path))

    def test_save_and_load_round_trip_and_the_signature_gate(self) -> None:
        facts = effect_facts_from_document("fx_a", decode_effect_binary(FIXTURE.read_bytes()))
        broken = EffectFacts(
            stem="fx_b", name="", emitters=(), textures=(), meshes=(), box_min=(0.0, 0.0, 0.0), box_max=(0.0, 0.0, 0.0),
            infinite_emitter=False, infinite_particle=False, has_lights=False, max_spawnable_time=0.0, life_cycle_time=0.0,
            byte_length=0, walk_note="unexpected magic",
        )
        catalogue = EffectCatalogue(facts={"fx_a": facts, "fx_b": broken}, signature=f"{CATALOGUE_SCHEMA}:2:12345")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sub" / "effects.json"
            save_effect_catalogue(catalogue, path)
            loaded = load_effect_catalogue(path)
            self.assertIsNotNone(loaded)
            self.assertEqual(len(loaded), 2)
            self.assertEqual(loaded.get("fx_a").emitters, facts.emitters)
            self.assertEqual(loaded.get("fx_a").box_max, facts.box_max)
            self.assertEqual(loaded.get("fx_b").walk_note, "unexpected magic")
            self.assertEqual(loaded.signature, catalogue.signature)
            self.assertIsNotNone(load_effect_catalogue(path, signature=catalogue.signature))
            self.assertIsNone(load_effect_catalogue(path, signature="1:3:999"), "another effect population")
            path.write_text("{not json", encoding="utf-8")
            self.assertIsNone(load_effect_catalogue(path))
            self.assertIsNone(load_effect_catalogue(Path(folder) / "missing.json"))

    def test_a_failed_atomic_replace_keeps_the_previous_cache(self) -> None:
        catalogue = EffectCatalogue(signature="1:0:0")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "effects.json"
            path.write_text("previous", encoding="utf-8")
            with patch("cdmw.services.effect_catalogue.os.replace", side_effect=OSError("locked")):
                with self.assertRaisesRegex(OSError, "locked"):
                    save_effect_catalogue(catalogue, path)
            self.assertEqual(path.read_text(encoding="utf-8"), "previous")
            self.assertEqual(tuple(path.parent.glob(".*.tmp")), ())


class DependencyLoopClassificationTests(unittest.TestCase):
    def test_variation_overrides_disabled_emitters_and_optional_presets_resolve_accurately(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from cdmw.core.effect_writer import serialize_effect, set_typed_value
        from cdmw.services.effect_catalogue import build_effect_catalogue
        from cdmw.ui.new_item.effect_library_model import EffectLibraryRow
        from tests.test_effect_authoring import Snapshot, STEM

        snapshot = Snapshot()
        paem_path = "effect/binary__/emitter/cdem_last_fire_circle_trail_001a.paem"
        pae_path = f"effect/binary__/releasebin/{STEM}.pae"

        # 1) Override a looping .paem's _loopCount to 0 AND remove other variations -> One-shot (not Loop)
        doc = decode_effect_binary(snapshot.data[pae_path])
        variations = list(doc.root.child("_emitterVariationDataArray"))
        emb0 = variations[0].child("_internalEmitterData")
        assert set_typed_value(doc, emb0.child("_spawnData"), "_loopCount", 0)
        doc.root.children = [(k, (variations[0],) if k == "_emitterVariationDataArray" else v) for k, v in doc.root.children]
        doc.root.values = [v for v in doc.root.values if v.name not in ("_hasInfiniteEmitter", "_hasInfiniteLifeTimeParticle")]
        # Drop any optional missing .parg so missing_dependencies has only optional preset (or none); add an optional preset path
        paem_doc = decode_effect_binary(snapshot.data[paem_path])
        assert set_typed_value(paem_doc, paem_doc.root.child("_spawnData"), "_loopCount", -1)
        assert set_typed_value(paem_doc, paem_doc.root.child("_spawnData"), "_isInfiniteParticle", 0)
        snapshot.data[paem_path] = serialize_effect(snapshot.data[paem_path], paem_doc)
        snapshot.data["effect/binary__/releasebin/one_shot_override.pae"] = serialize_effect(snapshot.data[pae_path], doc)

        # 2) Disable a variation whose base .paem is missing/looping -> ignored in active dependencies -> One-shot
        doc_dis = decode_effect_binary(snapshot.data[pae_path])
        vars_dis = list(doc_dis.root.child("_emitterVariationDataArray"))
        assert set_typed_value(doc_dis, vars_dis[0].child("_internalEmitterData"), "_enableParticleRender", 0)
        doc_dis.root.children = [(k, (vars_dis[0],) if k == "_emitterVariationDataArray" else v) for k, v in doc_dis.root.children]
        doc_dis.root.values = [v for v in doc_dis.root.values if v.name not in ("_hasInfiniteEmitter", "_hasInfiniteLifeTimeParticle")]
        snapshot.data["effect/binary__/releasebin/disabled_missing.pae"] = serialize_effect(snapshot.data[pae_path], doc_dis)

        # 3) Active variation referencing a looping .paem with _isInfiniteParticle=1 -> Loop
        paem_inf_doc = decode_effect_binary(snapshot.data[paem_path])
        assert set_typed_value(paem_inf_doc, paem_inf_doc.root.child("_spawnData"), "_loopCount", 0)
        assert set_typed_value(paem_inf_doc, paem_inf_doc.root.child("_spawnData"), "_isInfiniteParticle", 1)
        inf_paem_path = "effect/binary__/emitter/cdem_material_firefly_alpha_uberstandard.paem"
        snapshot.data[inf_paem_path] = serialize_effect(snapshot.data[paem_path], paem_inf_doc)

        snapshot.effect_stems = ("one_shot_override", "inf_particle_fx")
        snapshot.data["effect/binary__/releasebin/inf_particle_fx.pae"] = snapshot.data["effect/binary__/releasebin/one_shot_override.pae"]
        doc_inf = decode_effect_binary(snapshot.data["effect/binary__/releasebin/inf_particle_fx.pae"])
        # Use variation[1] if present from original pae (cdem_material_firefly_alpha_uberstandard)
        orig_doc = decode_effect_binary(snapshot.data[pae_path])
        v1 = orig_doc.root.child("_emitterVariationDataArray")[1]
        assert set_typed_value(orig_doc, v1.child("_internalEmitterData").child("_spawnData"), "_loopCount", 0)
        orig_doc.root.children = [(k, (v1,) if k == "_emitterVariationDataArray" else v) for k, v in orig_doc.root.children]
        orig_doc.root.values = [v for v in orig_doc.root.values if v.name not in ("_hasInfiniteEmitter", "_hasInfiniteLifeTimeParticle")]
        snapshot.data["effect/binary__/releasebin/inf_particle_fx.pae"] = serialize_effect(snapshot.data[pae_path], orig_doc)

        snapshot.effect_stems = ("one_shot_override", "disabled_missing", "inf_particle_fx")
        snapshot.entries = {p: SimpleNamespace(path=p, orig_size=len(b)) for p, b in snapshot.data.items()}
        snapshot.entry = snapshot.entries.__getitem__
        snapshot.read_entry = lambda entry: snapshot.data[entry.path]

        from cdmw.services.effect_catalogue import build_effect_catalogue
        catalogue = build_effect_catalogue(snapshot)
        self.assertEqual(EffectLibraryRow.from_stem("one_shot_override", catalogue.get("one_shot_override")).behavior, "One-shot")
        self.assertEqual(EffectLibraryRow.from_stem("inf_particle_fx", catalogue.get("inf_particle_fx")).behavior, "Loop")

        # Remove paem_path to verify disabled variations do not surface missing_dependencies or Unknown
        snapshot_no_paem = Snapshot()
        snapshot_no_paem.data[pae_path] = snapshot.data["effect/binary__/releasebin/disabled_missing.pae"]
        del snapshot_no_paem.data[paem_path]
        snapshot_no_paem.effect_stems = (STEM,)
        snapshot_no_paem.entries = {p: SimpleNamespace(path=p, orig_size=len(b)) for p, b in snapshot_no_paem.data.items()}
        snapshot_no_paem.entry = snapshot_no_paem.entries.__getitem__
        snapshot_no_paem.read_entry = lambda entry: snapshot_no_paem.data[entry.path]
        cat_dis = build_effect_catalogue(snapshot_no_paem)
        self.assertEqual(EffectLibraryRow.from_stem(STEM, cat_dis.get(STEM)).behavior, "One-shot")
        self.assertNotIn(paem_path, cat_dis.get(STEM).missing_dependencies)


if __name__ == "__main__":
    unittest.main()
