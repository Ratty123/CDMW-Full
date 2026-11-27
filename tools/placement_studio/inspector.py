"""Inspector text for a socket and for an equipment row.

Pure formatting, split out of `window.py` so it stays under the repository's 1,000-line owner
ceiling — and so the text can be exercised without constructing a Qt window.
"""

from __future__ import annotations

from typing import Dict, Optional

from .clip_names import part_label, socket_label
from .model import PlacementBinding, Vec3


def _body_socket_using(session, child_socket: str) -> str:
    """The body socket a child socket is paired with, so a world point can be composed."""

    for binding in session.bindings():
        if binding.part.in_child_socket == child_socket:
            return binding.part.in_socket
        if binding.part.out_child_socket == child_socket:
            return binding.part.out_socket
    return ""


def _friendly_socket(name: str) -> str:
    if not name:
        return "-"
    label = socket_label(name)
    return f"{label} ({name})" if label and label != name else name


def _friendly_part(name: str) -> str:
    if not name:
        return "-"
    label = part_label(name)
    return f"{label} ({name})" if label and label != name else name


def describe_socket(session, socket_name: str) -> str:
    """Everything known about one socket, including what moves if it changes."""

    if session is None:
        return ""
    placed = session.placed(socket_name)
    usage = session.usage(socket_name)
    lines = [f"Attach Point: {_friendly_socket(socket_name)}", ""]

    if placed is None:
        weapon = session.weapon
        child = weapon.sockets.get(socket_name) if weapon is not None else None
        if child is None:
            lines.append("Not a body attach point on this model, and not defined by the selected item.")
            return "\n".join(lines)

        roll, pitch, yaw = child.rotation.to_euler_degrees()
        normalized = "" if child.rotation.is_normalized() else " [NOT NORMALIZED]"
        lines += [
            f"  Type          Item grip / offset socket",
            f"  Item file     {weapon.weapon_id}",
            f"  Offset (m)    {child.translation.format()}",
            f"  Angle (deg)   roll {roll:.2f}  pitch {pitch:.2f}  yaw {yaw:.2f}"
            + (" [gimbal lock near 90 deg]" if child.rotation.near_gimbal_lock else ""),
            "",
            "This point offsets the item after it attaches to a body point; rotating it changes how it is held.",
            "",
        ]
        composed = session.attachment_point(_body_socket_using(session, socket_name), socket_name)
        if composed is not None:
            lines += [
                "Composed world position",
                f"  world (m)     {composed.x:.4f}, {composed.y:.4f}, {composed.z:.4f}",
                "",
            ]
        usage = session.usage(socket_name)
        lines.append(f"What moves if this changes ({usage.total} part(s))")
        if usage.empty:
            lines.append("  Nothing currently routes through this point.")
        for name in sorted(set(usage.stowed) | set(usage.held) | set(usage.child_offset)):
            lines.append(f"  - {_friendly_part(name)}")
        lines += [
            "",
            "Technical details",
            f"  quaternion    {child.rotation.format()}{normalized}",
            f"  source xml    {child.source_file}",
        ]
        return "\n".join(lines)

    socket = placed.socket
    world = placed.world_position
    normalized = "" if socket.rotation.is_normalized() else " [NOT NORMALIZED]"
    roll, pitch, yaw = socket.rotation.to_euler_degrees()
    euler_line = f"  Angle (deg)   roll {roll:.2f}  pitch {pitch:.2f}  yaw {yaw:.2f}"
    if socket.rotation.near_gimbal_lock:
        euler_line += " [gimbal lock near 90 deg]"
    lines += [
        f"  Parent bone   {socket.parent_bone or '(world space)'}",
        f"  Offset (m)    {socket.translation.format()} ({placed.offset_from_bone:.4f} m from bone)",
        f"  World (m)     {world.x:.4f}, {world.y:.4f}, {world.z:.4f}",
        euler_line,
        "",
    ]

    chain = session.bone_chain(socket_name)
    if chain:
        lines.append(f"Bone chain ({len(chain)})")
        lines.append("  " + " -> ".join(chain[:8]) + (" -> ..." if len(chain) > 8 else ""))
        lines.append("")

    lines.append(f"What moves if this changes ({usage.total} part(s))")
    if usage.empty:
        lines.append("  Nothing currently routes through this point.")
    for label, names in (
        ("Put away", usage.stowed),
        ("In hand", usage.held),
        ("Item grip", usage.child_offset),
    ):
        if names:
            lines.append(f"  {label}:")
            lines.extend(f"    {_friendly_part(name)}" for name in sorted(names))

    siblings = session.sockets_on_bone(socket.parent_bone) if socket.parent_bone else []
    if len(siblings) > 1:
        lines += ["", f"Other points on {socket.parent_bone}"]
        lines.append("  " + ", ".join(_friendly_socket(n) for n in siblings if n != socket_name))
    lines += [
        "",
        "Technical details",
        f"  quaternion    {socket.rotation.format()}{normalized}",
        f"  source xml    {socket.source_file}",
    ]
    return "\n".join(lines)


def describe_part(
    session,
    binding: PlacementBinding,
    points: Dict[str, Optional[Vec3]],
) -> str:
    """Routing and resolved attachment points for one equipment row."""

    part = binding.part
    lines = [
        f"Equipment Slot: {_friendly_part(part.part_name)}",
        "",
        f"  Category      {part.category}",
        f"  Weapon type   {part.weapon_type or '(n/a)'}",
        f"  Side          {part.side or '(n/a)'}",
        f"  Sheath part   {part.weapon_case_part or '(none - unsheathed)'}",
        "",
        "Routing",
        f"  Put away      body={_friendly_socket(part.in_socket)} | grip={part.in_child_socket or '-'}",
        f"  In hand       body={_friendly_socket(part.out_socket)} | grip={part.out_child_socket or '-'}",
    ]
    if part.bag_socket or part.vehicle_bag_socket:
        lines.append(
            f"  Bag / Mount   bag={part.bag_socket or '-'} | vehicle={part.vehicle_bag_socket or '-'}"
        )
    lines.append("")

    lines.append("Composed Attachment Points")
    for label, role in (("Put away", "stowed"), ("In hand", "held")):
        point = points.get(role)
        lines.append(
            f"  {label:<10} {point.x:.4f}, {point.y:.4f}, {point.z:.4f}"
            if point
            else f"  {label:<10} unresolved"
        )

    gaps = binding.unresolved()
    if gaps:
        lines += ["", f"Unresolved sockets: {', '.join(gaps)}"]
        if session is not None and session.weapon is None:
            lines.append("  Select a weapon above: item grip points come from the weapon's own file.")

    if binding.case_binding is not None:
        case = binding.case_binding
        lines += [
            "",
            f"Companion Sheath ({_friendly_part(case.part_name)})",
            f"  Put away      body={_friendly_socket(case.part.in_socket)} | grip={case.part.in_child_socket or '-'}",
            "  A sheath normally shares the weapon's body socket so both move together.",
        ]
    lines += [
        "",
        "Technical details",
        f"  source xml    {part.source_file}",
    ]
    return "\n".join(lines)
