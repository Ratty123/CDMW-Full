"""Bounded, cached dependency metadata for effect discovery."""
from dataclasses import dataclass, replace

from cdmw.core.effect_binary import EffectBinaryError, decode_effect_binary
from cdmw.core.effect_edit import emitter_paths_of, preset_names_of, preset_path
from cdmw.domain.cancellation import raise_if_cancelled

EFFECT_BINARY_EXTENSIONS = ('.pae', '.paem', '.parg', '.pasg')


def effect_binary_entries(snapshot, *, stop_event=None):
    # A resident mapping decodes ArchiveEntry values on access. Iterating items()
    # decoded millions of unrelated entries just to check an effects cache hit.
    paths = getattr(snapshot, '_effect_binary_paths', None)
    paths = snapshot.entries if paths is None else paths
    found = []
    raise_if_cancelled(stop_event, 'Effect indexing cancelled.')
    for path in paths:
        raise_if_cancelled(stop_event, 'Effect indexing cancelled.')
        if path.startswith('effect/binary__/') and path.endswith(EFFECT_BINARY_EXTENSIONS):
            found.append((path, snapshot.entries[path]))
    return sorted(found)


@dataclass(frozen=True)
class Dependency:
    paths: tuple = ()
    textures: tuple = ()
    meshes: tuple = ()
    names: tuple = ()
    loops: bool = False
    note: str = ''
    loop_count: int | None = None
    infinite_particle: bool = False
    enabled: bool | None = None
    spawn_count_max: float | None = None


def _spawn_node(root):
    spawn = root.child('_spawnData')
    return spawn if getattr(spawn, 'values', None) is not None or getattr(spawn, 'children', None) is not None else None


def _bool_val(node, name):
    val = node.value(name) if node is not None else None
    return bool(val.value) if val is not None else None


def _int_val(node, name):
    val = node.value(name) if node is not None else None
    if val is not None and isinstance(val.value, (int, float)):
        return int(val.value)
    return None


def _float_val(node, name):
    val = node.value(name) if node is not None else None
    if val is not None and isinstance(val.value, (int, float)):
        return float(val.value)
    return None


def describe(document):
    metadata = document.catalogue_metadata
    presets = metadata.presets if metadata is not None else preset_names_of(document)
    paths = (*emitter_paths_of(document), *(preset_path(kind, name) for kind, name in presets))
    resources = document.resources()
    root = document.root
    spawn = _spawn_node(root)
    loop_count = _int_val(spawn, '_loopCount')
    inf_particle = bool(_bool_val(spawn, '_isInfiniteParticle'))
    enabled = _bool_val(root, '_enableParticleRender')
    spawn_max = _float_val(spawn, '_spawnCountMax')
    return Dependency(
        tuple(dict.fromkeys(paths)),
        tuple(p for p in resources if p.endswith('.dds') and 'nonetexture' not in p.casefold()),
        tuple(p for p in resources if p.endswith(('.pam', '.pac'))),
        tuple(name for _kind, name in presets),
        metadata.any_infinite_loop if metadata is not None else any(v.name == '_loopCount' and v.value == -1 for v in root.all_values()),
        '' if document.walk_complete else document.walk_note,
        loop_count=loop_count,
        infinite_particle=inf_particle,
        enabled=enabled,
        spawn_count_max=spawn_max,
    )


class DependencyIndex:
    def __init__(self, snapshot, check_cancelled):
        self.snapshot = snapshot
        self.check_cancelled = check_cancelled
        self.cache = {}

    def _active_variation_paths(self, root):
        variations = root.child('_emitterVariationDataArray')
        if not isinstance(variations, tuple) or not variations:
            return None
        paths = []
        for variation in variations:
            emb = variation.child('_internalEmitterData')
            if isinstance(emb, tuple):
                emb = emb[0] if emb else None
            if emb is None:
                continue
            if _bool_val(emb, '_enableParticleRender') is False:
                continue
            if _float_val(_spawn_node(emb), '_spawnCountMax') == 0.0:
                continue
            base_path = emb.type_name.lstrip('/')
            if base_path.startswith('effect/') and base_path.endswith('.paem'):
                paths.append(base_path)
            for value in emb.all_values():
                if value.name == '_renderGroupPreset' and str(value.value or ''):
                    paths.append(preset_path('render', str(value.value)))
                elif value.name == '_simulationGroupPreset' and str(value.value or ''):
                    paths.append(preset_path('simulation', str(value.value)))
        return tuple(dict.fromkeys(paths))

    def _resolve_variations(self, root):
        variations = root.child('_emitterVariationDataArray')
        if not isinstance(variations, tuple) or not variations:
            return None
        infinite_emitter = False
        infinite_particle = False
        resolved_any = False
        for variation in variations:
            emb = variation.child('_internalEmitterData')
            if isinstance(emb, tuple):
                emb = emb[0] if emb else None
            if emb is None:
                continue
            resolved_any = True
            base_path = emb.type_name.lstrip('/')
            row = self.cache.get(base_path) if base_path != 'EmitterData' else None
            emb_enabled = _bool_val(emb, '_enableParticleRender')
            eff_enabled = emb_enabled if emb_enabled is not None else (row.enabled if row is not None and row.enabled is not None else True)
            if not eff_enabled:
                continue
            emb_spawn = _spawn_node(emb)
            emb_max = _float_val(emb_spawn, '_spawnCountMax')
            eff_max = emb_max if emb_max is not None else (row.spawn_count_max if row is not None else None)
            if eff_max == 0.0:
                continue
            emb_loop = _int_val(emb_spawn, '_loopCount')
            eff_loop = emb_loop if emb_loop is not None else (row.loop_count if row is not None else None)
            if eff_loop == -1:
                infinite_emitter = True
            emb_inf_p = _bool_val(emb_spawn, '_isInfiniteParticle')
            eff_inf_p = emb_inf_p if emb_inf_p is not None else (row.infinite_particle if row is not None else False)
            if eff_inf_p:
                infinite_particle = True
        if not resolved_any:
            return None
        return infinite_emitter, infinite_particle

    def enrich(self, facts, document):
        root = describe(document)
        active_paths = self._active_variation_paths(document.root)
        queue = list(root.paths if active_paths is None else active_paths)
        seen, missing, notes = set(), set(), set()
        textures, meshes, names = set(facts.textures), set(facts.meshes), set(root.names)
        while queue:
            self.check_cancelled()
            path = queue.pop()
            if path in seen:
                continue
            seen.add(path)
            if len(seen) > 1024:
                notes.add('Dependency traversal exceeded 1024 definitions.')
                break
            if not self.snapshot.has_entry(path):
                missing.add(path)
                continue
            if path not in self.cache:
                try:
                    raw = self.snapshot.read_entry(self.snapshot.entry(path))
                    self.cache[path] = describe(decode_effect_binary(bytes(raw), metadata_only=True))
                except (EffectBinaryError, ValueError, OSError) as exc:
                    self.cache[path] = Dependency(note=str(exc))
            row = self.cache[path]
            queue.extend(row.paths)
            textures.update(row.textures)
            meshes.update(row.meshes)
            names.update(row.names)
            if row.note:
                notes.add(f'{path}: {row.note}')
        resolved = self._resolve_variations(document.root)
        if resolved is not None:
            root_inf_e = bool(_bool_val(document.root, '_hasInfiniteEmitter'))
            root_inf_p = bool(_bool_val(document.root, '_hasInfiniteLifeTimeParticle'))
            inf_emitter = root_inf_e or resolved[0]
            inf_particle = root_inf_p or resolved[1]
        else:
            inf_emitter = facts.infinite_emitter or any(self.cache[p].loops for p in seen if p in self.cache)
            inf_particle = facts.infinite_particle or any(self.cache[p].infinite_particle for p in seen if p in self.cache)
        return replace(facts, textures=tuple(sorted(textures)), meshes=tuple(sorted(meshes)),
                       presets=tuple(sorted(names)), dependencies=tuple(sorted(seen)),
                       missing_dependencies=tuple(sorted(missing)), dependency_notes=tuple(sorted(notes)),
                       infinite_emitter=inf_emitter, infinite_particle=inf_particle)
