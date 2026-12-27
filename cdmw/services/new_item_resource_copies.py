"""Private DDS bindings for model materials already owned by an item plan."""
from hashlib import sha256
from pathlib import PurePosixPath

from cdmw.core.pac_xml_references import parse_pac_xml_references
from cdmw.core.pathc_format import PathcError, pathc_checksum, validate_dds_payload


def private_texture_path(stem, source_path, *, attempt=0):
    """A stable item-owned destination for one exact stock texture pathname."""
    from cdmw.core.pathc_format import _TAG_BY_SUFFIX

    source_path = source_path.replace("\\", "/").lower()
    seed = source_path if not attempt else f"{source_path}|{attempt}"
    name = sha256(seed.encode("utf-8")).hexdigest()[:16]
    # The game's texture registry, and DMM building it, tell a normal map or mask from a
    # colour texture by the name's last suffix; a copy keeps its source's.
    suffix = PurePosixPath(source_path).stem.rsplit("_", 1)[-1] if "_" in PurePosixPath(source_path).stem else ""
    kind = f"_{suffix}" if suffix in _TAG_BY_SUFFIX else ""
    return str(PurePosixPath(source_path).with_name(f"{stem}_r{name}{kind}.dds"))


def available_texture_path(snapshot, stem, source, occupied, *, outputs=()):
    """Keep the original private name unless its archive path or PATHC key is taken.

    The registry has one row per checksum, including its opaque collision rows.
    During audit the candidate itself can be in the compiled outputs. All other
    names in the plan still reserve their checksums, as they did at allocation.
    """
    tables = (snapshot.pathc, *snapshot.dlc_pathcs)
    for attempt in range(1000):
        target = private_texture_path(stem, source, attempt=attempt)
        key = pathc_checksum(target)
        if key in occupied and target not in outputs:
            continue
        if snapshot.has_entry(target) or any(t is not None and t.index_of(key) is not None for t in tables):
            continue
        return target
    raise ValueError(f"Could not allocate a private texture name for {source}. Choose another item stem.")


def allocate_texture_path(planner, stem, source):
    return available_texture_path(planner.snapshot, stem, source, planner.texture_checksums)


def check_owned_resource_budget(planner, size):
    """Account logical output bytes and paths even when payload memory is shared."""
    from cdmw.services.independent_item_package import MAX_BLOB, MAX_FILES, MAX_TOTAL
    from cdmw.services.new_item_planning import NewItemPlanError

    if size > MAX_BLOB:
        raise NewItemPlanError("An independent owned resource exceeds the per-file size limit.")
    if len(planner.additions) >= MAX_FILES:
        raise NewItemPlanError("The independent owned resources exceed the file-count limit.")
    if planner.owned_resource_bytes + size > MAX_TOTAL:
        raise NewItemPlanError("The independent owned resources exceed the total size limit.")


def stock_material_names(stock):
    """The normalized resource paths a shipped material file names, or an empty set."""
    from cdmw.services.independent_item_package import virtual_path
    from cdmw.domain.new_item.independent import IndependentItemError

    if not stock:
        return frozenset()
    try:
        document = parse_pac_xml_references(bytes(stock))
    except ValueError:
        return frozenset()
    names = set()
    for reference in document.references:
        try:
            names.add(virtual_path(reference.path.replace("\\", "/").lower()))
        except (IndependentItemError, ValueError):
            continue
    return frozenset(names)


def copy_material_textures(planner, material, replacements, stock=None):
    """Relocate supported DDS paths in one owned material, preserving source pins.

    `stock` is the shipped material the owned one was made from. A texture the
    game itself does not ship, named by that shipped file, keeps its binding with
    a warning: the package cannot carry what the game never had.

    Explicit imported texture outputs keep their caller's existing destinations.
    Remaining typed DDS references receive unchanged private copies. Unsupported
    DDS layouts retain their borrowed binding and all existing dependency guards.
    Nothing here owns unselected materials, sockets, physics or other resources.
    """
    from cdmw.services.independent_item_package import virtual_path

    check_owned_resource_budget(planner, len(material))
    document = parse_pac_xml_references(material, check=planner.check)
    mapping = {}
    for source, target in replacements.items():
        source = virtual_path(source.replace("\\", "/").lower())
        target = virtual_path(target.replace("\\", "/").lower())
        if source in mapping and mapping[source] != target:
            raise ValueError("Ambiguous private texture source binding.")
        mapping[source] = target
    written, skipped = [], set()
    stock_names = stock_material_names(stock)
    owned_textures = {request.path.lower() for request in planner.additions if request.path.lower().endswith(".dds")}
    for reference in document.references:
        planner.check()
        if reference.tag != "ResourceReferencePath_ITexture" or not reference.path:
            continue
        source = virtual_path(reference.path.replace("\\", "/").lower())
        if not source.endswith(".dds") or source in mapping or source in skipped or source in owned_textures:
            continue
        # Missing references still refuse, including references absent from an
        # older package's source pins. No fallback supplies unverified bytes.
        # The one exception is a dangling reference the shipped file itself makes.
        if source in stock_names and source not in planner.private_texture_copies:
            if not planner.snapshot.has_entry(source):
                planner.warnings.append(
                    f"The game's own material file names a texture it does not ship; the reference is left as it is: {source}")
                skipped.add(source)
                continue
        entry = planner.snapshot.entry(source)
        target = planner.private_texture_copies.get(source)
        if target is None:
            check_owned_resource_budget(planner, max(0, int(entry.orig_size)))
            data = planner.snapshot.payload(source)
            try:
                validate_dds_payload(data)
            except PathcError as exc:
                planner.warnings.append(f"Texture {source} retains its source binding: {exc}")
                # Avoid repeated validation and repeated warnings within this
                # material while keeping the original attribute bytes intact.
                skipped.add(source)
                continue
            target = virtual_path(allocate_texture_path(planner, planner.new_stem, source))
            planner.add(entry, target, data, f"Private template texture: {target}")
            planner.private_texture_copies[source] = target
            written.append(target)
        mapping[source] = target
    return document.rewrite_textures(mapping, check=planner.check), tuple(written)
