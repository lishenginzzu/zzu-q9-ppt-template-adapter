"""Detailed, read-only PPTX master/layout/theme inspection."""
from __future__ import annotations

import hashlib
import posixpath
import zipfile
from pathlib import Path
from typing import Any

from .ooxml import (
    A_NS, MASTER_REL, P_NS, R_NS, THEME_REL, _estimate_fit,
    _inherited_font_size, _layout_master, _layout_shapes, _load_parts,
    _matching_master_placeholder, _parse_xml, _ph_kind, _placeholder,
    _presentation_part, _relationship_by_id, _resolve_target, _shape_text,
    _shape_xfrm, inspect_deck,
)

EXPECTED = {
    "title": "title", "ctrTitle": "title", "subTitle": "subtitle",
    "body": "body", "obj": "body_or_visual", "pic": "visual",
    "tbl": "table", "chart": "chart", "media": "media",
    "ftr": "footer", "sldNum": "slide_number", "dt": "date", "hdr": "header",
    "sldImg": "slide_image",
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _theme(parts: dict[str, bytes], master_part: str) -> dict[str, Any]:
    rels = _relationship_by_id(parts, master_part)
    theme_part = next((_resolve_target(master_part, rel["Target"]) for rel in rels.values()
                       if rel.get("Type") == THEME_REL and rel.get("TargetMode") != "External"), None)
    result: dict[str, Any] = {"part": theme_part, "fonts": {}, "colors": {}}
    if not theme_part or theme_part not in parts:
        return result
    root = _parse_xml(parts, theme_part)
    for level in ("majorFont", "minorFont"):
        node = root.find(".//a:" + level, {"a": A_NS})
        if node is not None:
            values = {}
            for kind in ("latin", "ea", "cs"):
                child = node.find("a:" + kind, {"a": A_NS})
                values[kind] = child.get("typeface") if child is not None else None
            result["fonts"][level] = values
    scheme = root.find(".//a:clrScheme", {"a": A_NS})
    if scheme is not None:
        for child in list(scheme):
            color = child.find("a:srgbClr", {"a": A_NS})
            if color is None:
                color = child.find("a:sysClr", {"a": A_NS})
            if color is not None:
                result["colors"][child.tag.rsplit("}", 1)[-1]] = color.get("val") or color.get("lastClr")
    return result


def _master_placeholder_map(master_root: Any) -> list[dict[str, Any]]:
    records = []
    for shape in _layout_shapes(master_root):
        index, kind = _ph_kind(_placeholder(shape))
        geometry = _shape_xfrm(shape)
        records.append({"idx": index, "type": kind, "expected": EXPECTED.get(kind, kind),
                        "geometry": geometry, "geometry_inherited": False})
    return records


def inspect_template(path: str | Path) -> dict[str, Any]:
    """Return layout names/indices, placeholder expectations, themes and hashes."""
    source = Path(path).resolve()
    parts, _ = _load_parts(source)
    presentation_part = _presentation_part(parts)
    presentation = _parse_xml(parts, presentation_part)
    presentation_rels = _relationship_by_id(parts, presentation_part)
    basic = inspect_deck(source)
    masters: list[dict[str, Any]] = []
    layouts: list[dict[str, Any]] = []
    master_list = presentation.find("p:sldMasterIdLst", {"p": P_NS})
    for master_index, master_id in enumerate(list(master_list) if master_list is not None else []):
        rel = presentation_rels.get(master_id.get("{%s}id" % R_NS, ""), {})
        master_part = _resolve_target(presentation_part, rel.get("Target", "")) if rel else None
        if not master_part or master_part not in parts:
            continue
        master_root = _parse_xml(parts, master_part)
        master_rels = _relationship_by_id(parts, master_part)
        master_record = {"master_index": master_index, "part": master_part,
                         "theme": _theme(parts, master_part),
                         "placeholders": _master_placeholder_map(master_root), "layouts": []}
        layout_list = master_root.find("p:sldLayoutIdLst", {"p": P_NS})
        for local_index, layout_id in enumerate(list(layout_list) if layout_list is not None else []):
            layout_rel = master_rels.get(layout_id.get("{%s}id" % R_NS, ""), {})
            layout_part = _resolve_target(master_part, layout_rel.get("Target", "")) if layout_rel else None
            if not layout_part or layout_part not in parts:
                continue
            layout_root = _parse_xml(parts, layout_part)
            common = layout_root.find("p:cSld", {"p": P_NS})
            name = (common.get("name") if common is not None else None) or posixpath.basename(layout_part)
            placeholders = []
            for shape in _layout_shapes(layout_root):
                index, kind = _ph_kind(_placeholder(shape))
                geometry = _shape_xfrm(shape)
                inherited = False
                if geometry is None:
                    master_shape = _matching_master_placeholder(master_root, index, kind)
                    geometry = _shape_xfrm(master_shape) if master_shape is not None else None
                    inherited = geometry is not None
                ph = {"idx": index, "type": kind}
                title = kind in ("title", "ctrTitle")
                size = _inherited_font_size(parts, presentation, layout_part, ph, title)
                record = {"idx": index, "type": kind, "expected": EXPECTED.get(kind, kind),
                          "geometry": geometry, "geometry_inherited": inherited,
                          "inherited_font_hundredths": size}
                if geometry:
                    fit = _estimate_fit([""], geometry, size, body=not title)
                    record["capacity"] = {"width_points": round(fit["available_width"], 2),
                                          "height_points": round(fit["available_height"], 2),
                                          "method": "Unicode/font-size estimate; final render remains authoritative"}
                placeholders.append(record)
            layout = {"id": "m%dl%d" % (master_index, local_index),
                      "global_index": len(layouts), "master_index": master_index,
                      "layout_index": local_index, "name": name, "part": layout_part,
                      "type": layout_root.get("type", ""), "master_part": master_part,
                      "placeholders": placeholders}
            layouts.append(layout)
            master_record["layouts"].append(layout["id"])
        masters.append(master_record)
    layout_names = {item["part"]: item["name"] for item in layouts}
    slides = []
    for slide in basic.get("slides", []):
        item = dict(slide)
        item["layout"] = layout_names.get(slide.get("layout_part"), "")
        slides.append(item)
    preserved = {name: _sha256(data) for name, data in parts.items()
                 if name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")) and not name.endswith("/")}
    return {"status": "ok", "path": str(source), "sha256": _sha256(source.read_bytes()),
            "bytes": source.stat().st_size, "slide_width": basic["slide_width"],
            "slide_height": basic["slide_height"], "masters": masters, "layouts": layouts,
            "slides": slides, "preserved_part_sha256": preserved,
            "coordinate_unit": "EMU", "layout_index_rule": "master_index/layout_index are zero-based within each master; global_index follows presentation master order"}


def layout_map_for_output(report: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in report.items() if key != "preserved_part_sha256"}
