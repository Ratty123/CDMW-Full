"""Bounded, cached dependency metadata for effect discovery."""
from collections.abc import Mapping
from dataclasses import dataclass, replace

from cdmw.core.effect_binary import EffectBinaryError, decode_effect_binary
from cdmw.core.effect_edit import emitter_paths_of, preset_names_of, preset_path
from cdmw.domain.cancellation import raise_if_cancelled

EFFECT_BINARY_EXTENSIONS = ('.pae', '.paem', '.parg', '.pasg')
_INFINITE_LOOP_SENTINEL = 1_000_000


def _is_infinite_loop_count(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and (value < 0 or value >= _INFINITE_LOOP_SENTINEL)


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
    infinite_particle_override: bool | None = None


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


def _variation_base_paem_path(variation, emb, known_paths=None):
    """Resolve the base `.paem` archive path for a variation, including null-`_internalEmitterData` entries."""

    if emb is not None:
        base_path = emb.type_name.lstrip('/')
        if base_path.startswith('effect/') and base_path.endswith('.paem'):
            return base_path
        return ''
    name_val = variation.value('_emitterDataName') if variation is not None else None
    raw_name = str(name_val.value or '').strip().replace('\\', '/') if name_val is not None else ''
    if not raw_name or raw_name.casefold() == 'none':
        return ''
    cleaned = raw_name.lstrip('/')
    if cleaned.lower().startswith('effect/') and cleaned.lower().endswith('.paem'):
        candidate = cleaned
    else:
        stem = cleaned.split('/', 1)[-1] if cleaned.startswith('emitter/') else cleaned.rsplit('/', 1)[-1]
        if stem.lower().endswith('.paem'):
            stem = stem[:-5]
        candidate = f'effect/binary__/emitter/{stem}.paem' if stem else ''
    if not candidate or not known_paths:
        return candidate
    if isinstance(known_paths, Mapping):
        if candidate in known_paths:
            return known_paths[candidate]
        return known_paths.get(candidate.rsplit('/', 1)[-1].casefold(), candidate)
    if candidate in known_paths:
        return candidate
    target_name = candidate.rsplit('/', 1)[-1].casefold()
    for path in known_paths:
        if isinstance(path, str) and path.lower().endswith('.paem') and path.rsplit('/', 1)[-1].casefold() == target_name:
            return path
    return candidate


def describe(document):
    metadata = document.catalogue_metadata
    presets = metadata.presets if metadata is not None else preset_names_of(document)
    paths = (*emitter_paths_of(document), *(preset_path(kind, name) for kind, name in presets))
    resources = document.resources()
    root = document.root
    spawn = _spawn_node(root)
    loop_count = _int_val(spawn, '_loopCount')
    if loop_count is None:
        loop_count = _int_val(root, '_loopCount')
    spawn_inf_p = _bool_val(spawn, '_isInfiniteParticle')
    root_inf_p = _bool_val(root, '_isInfiniteParticle')
    inf_p_override = spawn_inf_p if spawn_inf_p is not None else root_inf_p
    inf_particle = bool(inf_p_override)
    enabled = _bool_val(root, '_enableParticleRender')
    spawn_max = _float_val(spawn, '_spawnCountMax')
    if spawn_max is None:
        spawn_max = _float_val(root, '_spawnCountMax')
    any_inf = (metadata.any_infinite_loop if metadata is not None else False) or any(
        v.name == '_loopCount' and _is_infinite_loop_count(v.value) for v in root.all_values()
    )
    return Dependency(
        tuple(dict.fromkeys(paths)),
        tuple(p for p in resources if p.endswith('.dds') and 'nonetexture' not in p.casefold()),
        tuple(p for p in resources if p.endswith(('.pam', '.pac'))),
        tuple(name for _kind, name in presets),
        any_inf,
        '' if document.walk_complete else document.walk_note,
        loop_count=loop_count,
        infinite_particle=inf_particle,
        enabled=enabled,
        spawn_count_max=spawn_max,
        infinite_particle_override=inf_p_override,
    )


class DependencyIndex:
    def __init__(self, snapshot, check_cancelled):
        self.snapshot = snapshot
        self.check_cancelled = check_cancelled
        self.cache = {}
        raw_paths = getattr(snapshot, '_effect_binary_paths', None)
        if raw_paths is None:
            raw_paths = getattr(snapshot, 'entries', ())
        self._paem_lookup = {}
        for path in raw_paths:
            if isinstance(path, str) and path.lower().endswith('.paem'):
                self._paem_lookup[path] = path
                self._paem_lookup.setdefault(path.rsplit('/', 1)[-1].casefold(), path)

    def _known_paths(self, document=None):
        if document is None:
            return self._paem_lookup
        doc_paems = [p for p in document.resources() if isinstance(p, str) and p.lower().endswith('.paem')]
        if not doc_paems:
            return self._paem_lookup
        merged = dict(self._paem_lookup)
        for path in doc_paems:
            merged.setdefault(path, path)
            merged.setdefault(path.rsplit('/', 1)[-1].casefold(), path)
        return merged

    def _active_variation_paths(self, root, known_paths=None):
        variations = root.child('_emitterVariationDataArray')
        if not isinstance(variations, tuple) or not variations:
            return None
        lookup = self._paem_lookup if known_paths is None else known_paths
        paths = []
        for variation in variations:
            emb = variation.child('_internalEmitterData')
            if isinstance(emb, tuple):
                emb = emb[0] if emb else None
            if emb is not None:
                if _bool_val(emb, '_enableParticleRender') is False:
                    continue
                if _float_val(_spawn_node(emb), '_spawnCountMax') == 0.0:
                    continue
            base_path = _variation_base_paem_path(variation, emb, lookup)
            if base_path:
                paths.append(base_path)
            if emb is not None:
                for value in emb.all_values():
                    if value.name == '_renderGroupPreset' and str(value.value or ''):
                        paths.append(preset_path('render', str(value.value)))
                    elif value.name == '_simulationGroupPreset' and str(value.value or ''):
                        paths.append(preset_path('simulation', str(value.value)))
        return tuple(dict.fromkeys(paths))

    def _resolve_variations(self, root, known_paths=None):
        variations = root.child('_emitterVariationDataArray')
        if not isinstance(variations, tuple) or not variations:
            return None
        lookup = self._paem_lookup if known_paths is None else known_paths
        infinite_emitter = False
        infinite_particle = False
        resolved_any = False
        for variation in variations:
            emb = variation.child('_internalEmitterData')
            if isinstance(emb, tuple):
                emb = emb[0] if emb else None
            base_path = _variation_base_paem_path(variation, emb, lookup)
            row = self.cache.get(base_path) if base_path else None
            if emb is None and row is None:
                continue
            resolved_any = True
            emb_enabled = _bool_val(emb, '_enableParticleRender') if emb is not None else None
            eff_enabled = emb_enabled if emb_enabled is not None else (row.enabled if row is not None and row.enabled is not None else True)
            if not eff_enabled:
                continue
            emb_spawn = _spawn_node(emb) if emb is not None else None
            emb_max = _float_val(emb_spawn, '_spawnCountMax')
            eff_max = emb_max if emb_max is not None else (row.spawn_count_max if row is not None else None)
            if eff_max == 0.0:
                continue
            sim_path = None
            if emb is not None:
                sim_name = next((str(v.value).strip() for v in emb.all_values() if v.name == '_simulationGroupPreset' and str(v.value or '').strip()), None)
                if sim_name:
                    sim_path = preset_path('simulation', sim_name)
            if sim_path is None and row is not None:
                sim_path = next((p for p in row.paths if p.lower().endswith('.pasg')), None)
            sim_row = self.cache.get(sim_path) if sim_path else None
            emb_loop = _int_val(emb_spawn, '_loopCount')
            sim_loop = sim_row.loop_count if sim_row is not None else None
            base_loop = row.loop_count if row is not None else None
            eff_loop = emb_loop if emb_loop is not None else (sim_loop if sim_loop is not None else base_loop)
            if _is_infinite_loop_count(eff_loop):
                infinite_emitter = True
            emb_inf_p = _bool_val(emb_spawn, '_isInfiniteParticle')
            sim_inf_p = sim_row.infinite_particle_override if sim_row is not None else None
            base_inf_p = row.infinite_particle if row is not None else False
            eff_inf_p = emb_inf_p if emb_inf_p is not None else (sim_inf_p if sim_inf_p is not None else base_inf_p)
            if eff_inf_p:
                infinite_particle = True
        if not resolved_any:
            return None
        return infinite_emitter, infinite_particle

    def enrich(self, facts, document):
        root = describe(document)
        known_paths = self._known_paths(document)
        active_paths = self._active_variation_paths(document.root, known_paths=known_paths)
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
        resolved = self._resolve_variations(document.root, known_paths=known_paths)
        missing_paem = any(p.lower().endswith('.paem') for p in missing)
        if resolved is not None and not missing_paem:
            inf_emitter, inf_particle = resolved
        elif resolved is not None:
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
