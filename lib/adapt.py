"""Adapt real starting slides to a target PPTX master without rasterizing content."""
from __future__ import annotations

import copy
import hashlib
import os
import posixpath
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Mapping

from .ooxml import (
    A_NS, CT_NS, IMAGE_REL, LAYOUT_REL, NOTES_CONTENT_TYPE, NOTES_MASTER_REL,
    NOTES_SLIDE_REL, P_NS, REL_NS, R_NS, SLIDE_CONTENT_TYPE, SLIDE_REL,
    EMU_PER_POINT, _choose_layout, _content_texts, _e, _ensure_media_type,
    _ensure_override, _estimate_fit, _fit_image, _font_size_from_shape,
    _image_size, _inherited_font_size, _layout_master, _layout_shapes,
    _load_parts, _next_part_number, _next_rid, _new_relationship, _notes_master_part,
    _notes_slide, _paragraph_text, _ph_kind, _placeholder, _picture,
    _presentation_part, _parse_xml, _q, _relationship_list, _relationships_xml,
    _relative_target, _rels_name, _resolve_target, _select_placeholder, _set_run_text,
    _shape_text, _shape_xfrm, _text_shape, _update_app_properties, _valid_geometry,
    _write_package, _xml_bytes, build_deck, inspect_deck,
)
from .template import inspect_template

SHAPE_TAGS = {_q(P_NS, name) for name in ("sp", "pic", "graphicFrame", "grpSp", "cxnSp", "contentPart")}
BODY_KINDS = {"body", "obj", "subTitle"}
FURNITURE = {"ftr", "sldNum", "dt", "hdr"}


def _norm(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _geometry(transform: ET.Element | None) -> dict[str, int] | None:
    if transform is None:
        return None
    off = transform.find("a:off", {"a": A_NS})
    ext = transform.find("a:ext", {"a": A_NS})
    if off is None or ext is None:
        return None
    try:
        values = {"x": int(off.get("x", "0")), "y": int(off.get("y", "0")),
                  "cx": int(ext.get("cx", "0")), "cy": int(ext.get("cy", "0"))}
    except (TypeError, ValueError):
        return None
    return values if values["cx"] > 0 and values["cy"] > 0 else None


def _get_xfrm(shape: ET.Element) -> dict[str, int] | None:
    candidates = [
        "p:spPr/a:xfrm", "p:grpSpPr/a:xfrm", "p:xfrm",
    ]
    for path in candidates:
        value = _geometry(shape.find(path, {"p": P_NS, "a": A_NS}))
        if value:
            return value
    return None


def _set_xfrm(shape: ET.Element, geometry: Mapping[str, int]) -> None:
    if shape.tag == _q(P_NS, "graphicFrame"):
        transform = shape.find("p:xfrm", {"p": P_NS})
        if transform is None:
            transform = ET.Element(_q(P_NS, "xfrm"))
            shape.insert(1, transform)
    elif shape.tag == _q(P_NS, "grpSp"):
        props = shape.find("p:grpSpPr", {"p": P_NS})
        if props is None:
            props = _e(shape, P_NS, "grpSpPr")
        transform = props.find("a:xfrm", {"a": A_NS})
        if transform is None:
            transform = ET.Element(_q(A_NS, "xfrm"))
            props.insert(0, transform)
    else:
        props = shape.find("p:spPr", {"p": P_NS})
        if props is None:
            props = _e(shape, P_NS, "spPr")
        transform = props.find("a:xfrm", {"a": A_NS})
        if transform is None:
            transform = ET.Element(_q(A_NS, "xfrm"))
            props.insert(0, transform)
    for child in list(transform):
        if child.tag in {_q(A_NS, "off"), _q(A_NS, "ext")}:
            transform.remove(child)
    off = _e(transform, A_NS, "off", x=int(geometry["x"]), y=int(geometry["y"]))
    ext = _e(transform, A_NS, "ext", cx=max(1, int(geometry["cx"])), cy=max(1, int(geometry["cy"])))
    transform.remove(off)
    transform.remove(ext)
    transform.insert(0, ext)
    transform.insert(0, off)
    if shape.tag == _q(P_NS, "grpSp"):
        if transform.find("a:chOff", {"a": A_NS}) is None:
            _e(transform, A_NS, "chOff", x=0, y=0)
        if transform.find("a:chExt", {"a": A_NS}) is None:
            _e(transform, A_NS, "chExt", cx=max(1, int(geometry["cx"])), cy=max(1, int(geometry["cy"])))


def _remove_xfrm(shape: ET.Element) -> None:
    for path in ("p:spPr/a:xfrm",):
        parent_path = path.rsplit("/", 1)[0]
        parent = shape.find(parent_path, {"p": P_NS})
        node = shape.find(path, {"p": P_NS, "a": A_NS})
        if parent is not None and node is not None:
            parent.remove(node)


def _shape_tree(root: ET.Element) -> ET.Element:
    tree = root.find("p:cSld/p:spTree", {"p": P_NS})
    if tree is None:
        raise ValueError("slide has no shape tree")
    return tree


def _top_shapes(root: ET.Element) -> list[ET.Element]:
    return [child for child in list(_shape_tree(root)) if child.tag in SHAPE_TAGS]


def _ph_of(shape: ET.Element) -> tuple[int, str] | None:
    ph = _placeholder(shape)
    return _ph_kind(ph) if ph is not None else None


def _set_ph(shape: ET.Element, target: Mapping[str, Any]) -> None:
    ph = _placeholder(shape)
    if ph is None:
        return
    kind = str(target.get("type", "body"))
    ph.set("type", kind)
    index = int(target.get("idx", 0))
    if index:
        ph.set("idx", str(index))
    else:
        ph.attrib.pop("idx", None)


def _remove_ph(shape: ET.Element) -> None:
    for path in ("p:nvSpPr/p:nvPr", "p:nvPicPr/p:nvPr"):
        parent = shape.find(path, {"p": P_NS})
        if parent is None:
            continue
        ph = parent.find("p:ph", {"p": P_NS})
        if ph is not None:
            parent.remove(ph)
            return


def _strip_theme_overrides(shape: ET.Element) -> None:
    for node in shape.iter():
        if node.tag not in {_q(A_NS, "rPr"), _q(A_NS, "defRPr"), _q(A_NS, "endParaRPr")}:
            continue
        node.attrib.pop("sz", None)
        for child in list(node):
            if child.tag in {_q(A_NS, "latin"), _q(A_NS, "ea"), _q(A_NS, "cs"), _q(A_NS, "solidFill")}:
                node.remove(child)


def _disable_autofit(root: ET.Element) -> int:
    changed = 0
    for body in root.iter(_q(A_NS, "bodyPr")):
        for child in list(body):
            if child.tag in {_q(A_NS, "normAutofit"), _q(A_NS, "spAutoFit")}:
                body.remove(child)
                changed += 1
        if body.find("a:noAutofit", {"a": A_NS}) is None:
            body.insert(0, ET.Element(_q(A_NS, "noAutofit")))
            changed += 1
    return changed


def _replace_shape_text(shape: ET.Element, values: Any) -> None:
    tx = shape.find("p:txBody", {"p": P_NS})
    if tx is None:
        raise ValueError("target placeholder is not a text shape")
    for paragraph in list(tx.findall("a:p", {"a": A_NS})):
        tx.remove(paragraph)
    if isinstance(values, (str, int, float)):
        values = [str(values)]
    values = [str(value) for value in (values or [""])]
    if not values:
        values = [""]
    for value in values:
        paragraph = _e(tx, A_NS, "p")
        _set_run_text(paragraph, value)


def _next_shape_id(root: ET.Element) -> int:
    values = []
    for node in root.iter(_q(P_NS, "cNvPr")):
        try:
            values.append(int(node.get("id", "0")))
        except ValueError:
            pass
    return max([1] + values) + 1


def _slide_number_shape(parent: ET.Element, shape_id: int, ph: Mapping[str, Any] | None,
                        geometry: Mapping[str, int] | None, number: int) -> ET.Element:
    shape = _text_shape(parent, shape_id, "Slide Number %d" % number, [str(number)],
                        ph=ph, geometry=geometry)
    if ph is not None and geometry:
        _set_xfrm(shape, geometry)
    paragraph = shape.find("p:txBody/a:p", {"p": P_NS, "a": A_NS})
    if paragraph is not None:
        for child in list(paragraph):
            paragraph.remove(child)
        field = _e(paragraph, A_NS, "fld", id="{%s}" % str(uuid.uuid4()).upper(), type="slidenum")
        field_properties = _e(field, A_NS, "rPr", lang="en-US", sz="900")
        fill = _e(field_properties, A_NS, "solidFill")
        _e(fill, A_NS, "srgbClr", val="666666")
        text = _e(field, A_NS, "t")
        text.text = str(number)
        _e(paragraph, A_NS, "endParaRPr", sz="900")
    return shape


def _source_ph_geometry(inspected: dict[str, Any], slide: Mapping[str, Any], index: int, kind: str) -> dict[str, int] | None:
    layout = next((item for item in inspected.get("layouts", []) if item.get("part") == slide.get("layout_part")), None)
    if not layout:
        return None
    ph = next((item for item in layout.get("placeholders", []) if item.get("idx") == index and
               (item.get("type") == kind or index != 0)), None)
    if ph and _valid_geometry(ph):
        return {key: int(ph[key]) for key in ("x", "y", "cx", "cy")}
    return None


def _target_ph_geometry(ph: Mapping[str, Any]) -> dict[str, int] | None:
    return {key: int(ph[key]) for key in ("x", "y", "cx", "cy")} if _valid_geometry(ph) else None


def _match_placeholder(index: int, kind: str, candidates: list[Mapping[str, Any]], used: set[int]) -> Mapping[str, Any] | None:
    available = [item for item in candidates if int(item.get("idx", 0)) not in used]
    exact = [item for item in available if int(item.get("idx", 0)) == index and item.get("type") == kind]
    if exact:
        return exact[0]
    if kind in ("title", "ctrTitle"):
        wanted = {"title", "ctrTitle"}
    elif kind == "subTitle":
        wanted = {"subTitle", "body", "obj"}
    elif kind in BODY_KINDS:
        wanted = {"body", "obj"}
    elif kind == "pic":
        wanted = {"pic", "obj"}
    else:
        wanted = {kind}
    matches = [item for item in available if item.get("type") in wanted]
    return matches[0] if matches else None


def _master_furniture(template_info: dict[str, Any], layout: Mapping[str, Any], kind: str) -> dict[str, Any] | None:
    detail = next((item for item in template_info.get("layouts", []) if item.get("part") == layout.get("part")), None)
    if not detail:
        return None
    master = next((item for item in template_info.get("masters", []) if item.get("part") == detail.get("master_part")), None)
    if not master:
        return None
    for ph in master.get("placeholders", []):
        if ph.get("type") != kind:
            continue
        record = {"idx": int(ph.get("idx", 0)), "type": kind, "inherited": True}
        geometry = ph.get("geometry")
        if geometry:
            record.update(geometry)
        return record
    return None


def _frame_for_extras(layout: Mapping[str, Any], used: set[int], slide_width: int, slide_height: int,
                      occupied_body: list[tuple[ET.Element, Mapping[str, Any]]]) -> tuple[dict[str, int], list[dict[str, Any]]]:
    fallbacks = []
    free = _select_placeholder(layout, ("body", "obj", "pic"), exclude=used)
    if free and _valid_geometry(free):
        return _target_ph_geometry(free), fallbacks
    text_occupied = [(shape, ph) for shape, ph in occupied_body if shape.tag == _q(P_NS, "sp")]
    if text_occupied:
        shape, body = text_occupied[0]
        frame = _target_ph_geometry(body) if _valid_geometry(body) else _get_xfrm(shape)
        if frame:
            left = dict(frame, cx=int(frame["cx"] * 0.46))
            right = {"x": frame["x"] + int(frame["cx"] * 0.52), "y": frame["y"],
                     "cx": int(frame["cx"] * 0.48), "cy": frame["cy"]}
            _set_xfrm(shape, left)
            fallbacks.append({"reason": "no free content placeholder; only the first text body is reflowed, mapped visuals retain inherited geometry",
                              "body_placeholder": body.get("idx"), "body_geometry": left, "visual_frame": right})
            return right, fallbacks
    frame = {"x": int(slide_width * 0.06), "y": int(slide_height * 0.22),
             "cx": int(slide_width * 0.88), "cy": int(slide_height * 0.62)}
    fallbacks.append({"reason": "no free text/content placeholder; unmapped source group uses a recorded safe frame and requires visual review",
                      "frame": frame, "requires_visual_review": True})
    return frame, fallbacks


def _scale_shapes(shapes: list[ET.Element], frame: Mapping[str, int]) -> list[dict[str, Any]]:
    items = [(shape, _get_xfrm(shape)) for shape in shapes]
    items = [(shape, geometry) for shape, geometry in items if geometry]
    if not items:
        return []
    x0 = min(geometry["x"] for _, geometry in items)
    y0 = min(geometry["y"] for _, geometry in items)
    x1 = max(geometry["x"] + geometry["cx"] for _, geometry in items)
    y1 = max(geometry["y"] + geometry["cy"] for _, geometry in items)
    width, height = max(1, x1 - x0), max(1, y1 - y0)
    scale = min(frame["cx"] / width, frame["cy"] / height, 1.0)
    draw_w, draw_h = width * scale, height * scale
    offset_x = frame["x"] + (frame["cx"] - draw_w) / 2
    offset_y = frame["y"] + (frame["cy"] - draw_h) / 2
    records = []
    for shape, old in items:
        new = {"x": int(round(offset_x + (old["x"] - x0) * scale)),
               "y": int(round(offset_y + (old["y"] - y0) * scale)),
               "cx": max(1, int(round(old["cx"] * scale))),
               "cy": max(1, int(round(old["cy"] * scale)))}
        _set_xfrm(shape, new)
        name_node = shape.find(".//p:cNvPr", {"p": P_NS})
        records.append({"shape": name_node.get("name") if name_node is not None else shape.tag.rsplit("}", 1)[-1],
                        "old": old, "new": new, "uniform_scale": round(scale, 6),
                        "aspect_ratio_delta": abs((new["cx"] / new["cy"]) - (old["cx"] / old["cy"]))})
    return records


def _explicit_sizes(shape: ET.Element) -> list[int]:
    values = []
    for node in shape.iter():
        if node.tag in {_q(A_NS, "rPr"), _q(A_NS, "defRPr"), _q(A_NS, "endParaRPr")} and node.get("sz"):
            try:
                size = int(node.get("sz", ""))
                if size > 0:
                    values.append(size)
            except ValueError:
                pass
    return values


def _set_font_size(shape: ET.Element, size: int) -> None:
    for paragraph in shape.findall(".//a:p", {"a": A_NS}):
        for run in list(paragraph):
            if run.tag not in {_q(A_NS, "r"), _q(A_NS, "fld"), _q(A_NS, "br")}:
                continue
            rpr = run.find("a:rPr", {"a": A_NS})
            if rpr is None:
                rpr = ET.Element(_q(A_NS, "rPr"))
                run.insert(0, rpr)
            rpr.set("sz", str(size))
        end = paragraph.find("a:endParaRPr", {"a": A_NS})
        if end is None:
            end = _e(paragraph, A_NS, "endParaRPr")
        end.set("sz", str(size))


def _fit_adapted_text(root: ET.Element, parts: dict[str, bytes], presentation: ET.Element,
                      layout: Mapping[str, Any], page_id: Any, slide: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    records, overflow = [], []
    for shape in root.iter(_q(P_NS, "sp")):
        text = _shape_text(shape)
        if not text.strip():
            continue
        ph_value = _ph_of(shape)
        geometry = _get_xfrm(shape)
        ph = None
        if ph_value:
            index, kind = ph_value
            ph = next((item for item in layout.get("placeholders", []) if int(item.get("idx", 0)) == index), None)
            if ph and _valid_geometry(ph):
                geometry = _target_ph_geometry(ph)
        if not geometry:
            continue
        kind = ph_value[1] if ph_value else "body"
        if kind == "sldNum":
            continue
        sizes = _explicit_sizes(shape)
        if ph is not None:
            inherited = _inherited_font_size(parts, presentation, layout["part"], ph, kind in ("title", "ctrTitle"))
        else:
            inherited = 2400
        base = max(sizes) if sizes else inherited
        if kind in ("title", "ctrTitle"):
            floor = max(1800, base - 400)
        elif kind in FURNITURE:
            floor = max(800, base - 400)
        else:
            floor = max(1200, base - 400)
        paragraphs = [_paragraph_text(node) for node in shape.findall(".//a:p", {"a": A_NS})]
        chosen = base
        is_body = kind not in ("title", "ctrTitle") and kind not in FURNITURE
        fit = _estimate_fit(paragraphs, geometry, chosen, body=is_body)
        reductions = 0
        while fit["required_height"] > fit["available_height"] * 1.02 and reductions < 4 and chosen > floor:
            chosen = max(floor, chosen - 100)
            reductions += 1
            fit = _estimate_fit(paragraphs, geometry, chosen, body=is_body)
        if chosen != base:
            _set_font_size(shape, chosen)
        record = {"page_id": page_id, "slide": slide, "shape_kind": kind,
                  "initial_font_size": base / 100.0, "final_font_size": chosen / 100.0,
                  "minimum_font_size": floor / 100.0, "reduction_steps": reductions,
                  "required_height": round(fit["required_height"], 2),
                  "available_height": round(fit["available_height"], 2),
                  "result": "pass" if fit["required_height"] <= fit["available_height"] * 1.02 else "fail"}
        records.append(record)
        if record["result"] == "fail":
            overflow.append(dict(record, shape=kind))
    return records, overflow


class _Importer:
    """Copy related OPC parts, allocating new names and preserving rel IDs."""

    def __init__(self, source: dict[str, bytes], target: dict[str, bytes], source_ct: ET.Element,
                 target_ct: ET.Element, salt: str):
        self.source = source
        self.target = target
        self.source_ct = source_ct
        self.target_ct = target_ct
        self.salt = salt
        self.mapping: dict[str, str] = {}
        self.copied: list[dict[str, Any]] = []

    def _allocate(self, source_part: str) -> str:
        directory = posixpath.dirname(source_part)
        basename = posixpath.basename(source_part)
        stem, extension = posixpath.splitext(basename)
        number = 1
        while True:
            candidate = posixpath.join(directory, "%s_%s%d%s" % (stem, self.salt, number, extension))
            if candidate not in self.target:
                return candidate
            number += 1

    def _content_type(self, source_part: str, target_part: str) -> None:
        source_name = "/" + source_part
        for override in self.source_ct.findall(_q(CT_NS, "Override")):
            if override.get("PartName") == source_name:
                _ensure_override(self.target_ct, target_part, override.get("ContentType", ""))
                return
        extension = posixpath.splitext(source_part)[1].lstrip(".")
        for default in self.source_ct.findall(_q(CT_NS, "Default")):
            if default.get("Extension", "").casefold() == extension.casefold():
                _ensure_media_type(self.target_ct, target_part, extension, default.get("ContentType", ""))
                return

    def copy_part(self, source_part: str, preferred: str | None = None) -> str:
        if source_part in self.mapping:
            return self.mapping[source_part]
        if source_part not in self.source:
            raise ValueError("missing related source part: " + source_part)
        target_part = preferred or self._allocate(source_part)
        while target_part in self.target and self.target.get(target_part) != self.source.get(source_part):
            target_part = self._allocate(source_part)
        self.mapping[source_part] = target_part
        data = self.source[source_part]
        self.target[target_part] = data
        self._content_type(source_part, target_part)
        rel_source = _rels_name(source_part)
        if rel_source in self.source:
            rel_root = _parse_xml(self.source, rel_source)
            for rel in list(rel_root):
                if rel.get("TargetMode") == "External":
                    continue
                old_target = _resolve_target(source_part, rel.get("Target", ""))
                if old_target not in self.source:
                    continue
                new_target = self.copy_part(old_target)
                rel.set("Target", _relative_target(target_part, new_target))
            self.target[_rels_name(target_part)] = _xml_bytes(rel_root, REL_NS)
        self.copied.append({"source": source_part, "target": target_part,
                            "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})
        return target_part


def _short_source_name(raw: str, max_len: int = 24) -> str:
    name = Path(str(raw).replace("\\", "/")).name or "source"
    if len(name) <= max_len:
        return name
    stem = Path(name).stem
    suffix = Path(name).suffix
    keep = max(6, max_len - len(suffix) - 1)
    return stem[:keep].rstrip("_- .") + "…" + suffix


def _footer_label(page: Mapping[str, Any], geometry: Mapping[str, int] | None = None) -> str:
    if page.get("footer") is not None:
        return str(page.get("footer") or "")[:180]
    max_chars = 64
    if geometry and geometry.get("cx"):
        avail_pt = max(60.0, geometry["cx"] / EMU_PER_POINT - 14.4)
        max_chars = max(28, min(96, int(avail_pt / 5.4)))
    labels = []
    short_labels = []
    for item in page.get("evidence", []):
        if not isinstance(item, Mapping):
            continue
        raw_src = str(item.get("source_id") or item.get("source") or "source")
        locator = item.get("page", item.get("slide", item.get("row", item.get("field", "?"))))
        prefix = "p." if item.get("page") is not None else ("s." if item.get("slide") is not None else "loc.")
        label = "%s %s%s" % (_short_source_name(raw_src, 22), prefix, locator)
        short = "%s %s%s" % (_short_source_name(raw_src, 12), prefix, locator)
        if label not in labels:
            labels.append(label)
            short_labels.append(short)
    if not labels:
        return ""
    for pool in (labels, short_labels):
        chosen = pool[:2]
        extra = len(pool) - len(chosen)
        text = "Sources: " + "; ".join(chosen) + (" (+%d)" % extra if extra > 0 else "")
        if len(text) <= max_chars:
            return text
    first = "Sources: " + short_labels[0] + (" (+%d)" % (len(short_labels) - 1) if len(short_labels) > 1 else "")
    if len(first) <= max_chars:
        return first
    return first[: max(12, max_chars - 1)].rstrip() + "…"


def _small_text_style(shape: ET.Element, size: int = 900, color: str = "666666") -> None:
    for run in shape.findall(".//a:r", {"a": A_NS}) + shape.findall(".//a:fld", {"a": A_NS}):
        properties = run.find("a:rPr", {"a": A_NS})
        if properties is None:
            properties = ET.Element(_q(A_NS, "rPr"))
            run.insert(0, properties)
        properties.set("sz", str(size))
        old_fill = properties.find("a:solidFill", {"a": A_NS})
        if old_fill is not None:
            properties.remove(old_fill)
        fill = ET.Element(_q(A_NS, "solidFill"))
        _e(fill, A_NS, "srgbClr", val=color)
        properties.insert(0, fill)
    for properties in shape.findall(".//a:endParaRPr", {"a": A_NS}):
        properties.set("sz", str(size))


def _scientific_texts(root: ET.Element) -> list[str]:
    result = []
    for shape in _top_shapes(root):
        name_node = shape.find(".//p:cNvPr", {"p": P_NS})
        shape_name = name_node.get("name", "") if name_node is not None else ""
        if shape_name.startswith(("Source Footer", "Slide Number", "Citation Footer")):
            continue
        ph = _ph_of(shape)
        if ph and ph[1] in FURNITURE:
            continue
        text = _shape_text(shape)
        if text.strip():
            result.append(_norm(text))
    return result


def _adapt_root(source_root: ET.Element, source_inspected: dict[str, Any], source_slide: Mapping[str, Any],
                target_parts: dict[str, bytes], target_presentation: ET.Element, target_layout: Mapping[str, Any],
                template_info: dict[str, Any], page: Mapping[str, Any], position: int,
                slide_width: int, slide_height: int) -> tuple[ET.Element, dict[str, Any], list[dict[str, Any]]]:
    root = copy.deepcopy(source_root)
    tree = _shape_tree(root)
    used: set[int] = set()
    mapped: list[tuple[ET.Element, Mapping[str, Any], int, str]] = []
    unmapped: list[ET.Element] = []
    removed_background = []
    placeholders = []
    candidates = list(target_layout.get("placeholders", []))
    candidate_keys = {(int(item.get("idx", 0)), item.get("type")) for item in candidates}
    for furniture_kind in ("ftr", "sldNum", "dt"):
        master_ph = _master_furniture(template_info, target_layout, furniture_kind)
        if master_ph and (int(master_ph.get("idx", 0)), furniture_kind) not in candidate_keys:
            candidates.append(master_ph)
    for shape in _top_shapes(root):
        name_node = shape.find(".//p:cNvPr", {"p": P_NS})
        shape_name = name_node.get("name", "") if name_node is not None else ""
        if shape_name.startswith(("Source Footer", "Citation Footer", "Slide Number ")):
            placeholders.append({"source_name": shape_name, "target_idx": None,
                                 "inheritance": "legacy generated furniture removed; target placeholder or recorded fallback is used"})
            tree.remove(shape)
            continue
        ph_value = _ph_of(shape)
        if not ph_value:
            geometry = _get_xfrm(shape)
            area = geometry["cx"] * geometry["cy"] if geometry else 0
            if (not page.get("preserve_source_decorations") and shape.tag == _q(P_NS, "sp") and
                    not _shape_text(shape).strip() and area >= slide_width * slide_height * 0.80):
                name = shape.find(".//p:cNvPr", {"p": P_NS})
                removed_background.append(name.get("name") if name is not None else "unnamed")
                tree.remove(shape)
                continue
            unmapped.append(shape)
            continue
        source_index, source_kind = ph_value
        target = _match_placeholder(source_index, source_kind, candidates, used)
        if target is None:
            geometry = _get_xfrm(shape) or _source_ph_geometry(source_inspected, source_slide, source_index, source_kind)
            _remove_ph(shape)
            if geometry:
                _set_xfrm(shape, geometry)
            if source_kind in FURNITURE:
                placeholders.append({"source_idx": source_index, "source_type": source_kind, "target_idx": None,
                                     "inheritance": "source furniture removed; target placeholder or recorded fallback is used"})
                tree.remove(shape)
            else:
                unmapped.append(shape)
            continue
        used.add(int(target.get("idx", 0)))
        _set_ph(shape, target)
        target_geometry = _target_ph_geometry(target)
        if shape.tag == _q(P_NS, "pic") and target_geometry:
            current = _get_xfrm(shape)
            if current:
                _set_xfrm(shape, _fit_image(target_geometry, current["cx"], current["cy"]))
        elif target_geometry:
            _remove_xfrm(shape)
        _strip_theme_overrides(shape)
        mapped.append((shape, target, source_index, source_kind))
        placeholders.append({"source_idx": source_index, "source_type": source_kind,
                             "target_idx": target.get("idx"), "target_type": target.get("type"),
                             "expected": target.get("type"), "geometry": target_geometry,
                             "inheritance": "layout/master placeholder; explicit geometry removed" if shape.tag != _q(P_NS, "pic") else "picture fitted proportionally inside inherited placeholder"})
    occupied_body = [(shape, target) for shape, target, _, kind in mapped if kind in BODY_KINDS]
    needs_extra_frame = bool(unmapped or page.get("visual"))
    if needs_extra_frame:
        extra_frame, fallbacks = _frame_for_extras(target_layout, used, slide_width, slide_height, occupied_body)
    else:
        fallbacks = []
        base_ph = _select_placeholder(target_layout, ("body", "obj", "subTitle"))
        extra_frame = _target_ph_geometry(base_ph) if base_ph else {"x": int(slide_width * 0.06), "y": int(slide_height * 0.22),
                                                                     "cx": int(slide_width * 0.88), "cy": int(slide_height * 0.62)}
    scale_records = _scale_shapes(unmapped, extra_frame) if unmapped else []
    content_mode = str(page.get("content_mode", "keep"))
    text_changes = []
    if content_mode == "edit":
        title_target = next(((shape, target) for shape, target, _, kind in mapped if kind in ("title", "ctrTitle")), None)
        desired_title = str(page.get("title", ""))
        if title_target and desired_title and _norm(_shape_text(title_target[0])) != _norm(desired_title):
            _replace_shape_text(title_target[0], [desired_title])
            text_changes.append("title")
        body_target = next(((shape, target) for shape, target, _, kind in mapped if kind in BODY_KINDS), None)
        desired_body = page.get("body", [])
        if isinstance(desired_body, str):
            desired_body = [desired_body]
        if body_target and desired_body:
            before = [_paragraph_text(p) for p in body_target[0].findall(".//a:p", {"a": A_NS})]
            if [_norm(value) for value in before if _norm(value)] != [_norm(value) for value in desired_body if _norm(value)]:
                _replace_shape_text(body_target[0], desired_body)
                text_changes.append("body")
        if page.get("clear_unused_body"):
            selected = body_target[0] if body_target else None
            for shape, target, _, kind in mapped:
                if kind in BODY_KINDS and shape is not selected:
                    _replace_shape_text(shape, [""])
                    text_changes.append("cleared unused body idx=%s" % target.get("idx"))
    slots = page.get("slots", {}) if isinstance(page.get("slots"), Mapping) else {}
    by_idx = {int(target.get("idx", 0)): shape for shape, target, _, _ in mapped}
    for slot, content in slots.items():
        try:
            index = int(slot)
        except (TypeError, ValueError):
            continue
        if index in by_idx:
            _replace_shape_text(by_idx[index], content)
            text_changes.append("slot:%d" % index)
    # Ensure requested title/body exist even when the old slide lacked those placeholders.
    if content_mode == "edit":
        for semantic, kinds, values in (("title", ("title", "ctrTitle"), [str(page.get("title", ""))]),
                                        ("body", ("body", "obj"), page.get("body", []))):
            if any(kind in kinds for _, _, _, kind in mapped):
                continue
            target = _select_placeholder(target_layout, kinds, exclude=used)
            if target is None or not values:
                continue
            shape = _text_shape(tree, _next_shape_id(root), "%s %d" % (semantic.title(), position),
                                values if isinstance(values, list) else [values], ph=target)
            used.add(int(target.get("idx", 0)))
            mapped.append((shape, target, -1, semantic))
            placeholders.append({"source_idx": None, "target_idx": target.get("idx"), "target_type": target.get("type"),
                                 "geometry": _target_ph_geometry(target), "inheritance": "new target-layout placeholder"})
            text_changes.append("new " + semantic)
    footer_ph = _select_placeholder(target_layout, ("ftr",), exclude=used) or _master_furniture(template_info, target_layout, "ftr")
    footer_box_geometry = _target_ph_geometry(footer_ph) or {"x": int(slide_width * 0.04), "y": slide_height - 360000,
                                                              "cx": int(slide_width * 0.84), "cy": 300000}
    footer_text = _footer_label(page, footer_box_geometry)
    existing_footer = next((shape for shape, target, _, _ in mapped if target.get("type") == "ftr"), None)
    if footer_text and existing_footer is not None:
        _replace_shape_text(existing_footer, [footer_text])
        _small_text_style(existing_footer)
        inherited_footer_geometry = _target_ph_geometry(footer_ph)
        if inherited_footer_geometry:
            _set_xfrm(existing_footer, inherited_footer_geometry)
    elif footer_text and footer_ph is not None:
        shape = _text_shape(tree, _next_shape_id(root), "Source Footer %d" % position, [footer_text], ph=footer_ph,
                            font_hundredths=900, color="666666")
        inherited_footer_geometry = _target_ph_geometry(footer_ph)
        if inherited_footer_geometry:
            _set_xfrm(shape, inherited_footer_geometry)
        used.add(int(footer_ph.get("idx", 0)))
        placeholders.append({"target_idx": footer_ph.get("idx"), "target_type": "ftr", "inheritance": "target footer placeholder"})
    elif footer_text:
        geometry = {"x": int(slide_width * 0.04), "y": slide_height - 360000,
                    "cx": int(slide_width * 0.84), "cy": 300000}
        _text_shape(tree, _next_shape_id(root), "Source Footer Fallback %d" % position, [footer_text],
                    geometry=geometry, font_hundredths=900, color="666666")
        fallbacks.append({"reason": "target template has no footer placeholder; consistent editable text fallback used", "geometry": geometry})
    number_ph = _select_placeholder(target_layout, ("sldNum",), exclude=used) or _master_furniture(template_info, target_layout, "sldNum")
    existing_number = next((shape for shape, target, _, _ in mapped if target.get("type") == "sldNum"), None)
    if existing_number is not None:
        inherited_number_geometry = _target_ph_geometry(number_ph)
        if inherited_number_geometry:
            _set_xfrm(existing_number, inherited_number_geometry)
        tx = existing_number.find("p:txBody", {"p": P_NS})
        if tx is not None:
            for p in list(tx.findall("a:p", {"a": A_NS})):
                tx.remove(p)
            p = _e(tx, A_NS, "p")
            field = _e(p, A_NS, "fld", id="{%s}" % str(uuid.uuid4()).upper(), type="slidenum")
            field_properties = _e(field, A_NS, "rPr", lang="en-US", sz="900")
            fill = _e(field_properties, A_NS, "solidFill")
            _e(fill, A_NS, "srgbClr", val="666666")
            _e(field, A_NS, "t").text = str(position)
            _e(p, A_NS, "endParaRPr", sz="900")
    elif number_ph is not None:
        _slide_number_shape(tree, _next_shape_id(root), number_ph, _target_ph_geometry(number_ph), position)
        used.add(int(number_ph.get("idx", 0)))
        placeholders.append({"target_idx": number_ph.get("idx"), "target_type": "sldNum", "inheritance": "target slide-number placeholder and slidenum field"})
    else:
        geometry = {"x": int(slide_width * 0.91), "y": slide_height - 360000,
                    "cx": int(slide_width * 0.05), "cy": 300000}
        _slide_number_shape(tree, _next_shape_id(root), None, geometry, position)
        fallbacks.append({"reason": "target template has no slide-number placeholder; editable slidenum field fallback used", "geometry": geometry})
    autofit_changes = _disable_autofit(root)
    fit_records, overflow = _fit_adapted_text(root, target_parts, target_presentation, target_layout,
                                               page.get("id", position), position)
    report = {"placeholders": placeholders, "text_changes": text_changes,
              "scaled_shapes": scale_records, "layout_fallbacks": fallbacks,
              "removed_source_background_shapes": removed_background, "autofit_changes": autofit_changes,
              "text_fit": fit_records, "overflow": overflow, "extra_frame": extra_frame,
              "source_scientific_texts": _scientific_texts(source_root),
              "final_scientific_texts": _scientific_texts(root)}
    report["content_preserved"] = (content_mode != "edit" and not slots and
                                    report["source_scientific_texts"] == report["final_scientific_texts"])
    return root, report, fallbacks


def _select_target_layout(layouts: list[Mapping[str, Any]], parts: dict[str, bytes], template_info: dict[str, Any],
                          page: Mapping[str, Any], position: int, has_visual: bool,
                          errors: list[dict[str, Any]]) -> Mapping[str, Any]:
    requested = page.get("layout")
    if isinstance(requested, (list, tuple)) and len(requested) == 2:
        wanted = "m%dl%d" % (int(requested[0]), int(requested[1]))
        detail = next((item for item in template_info.get("layouts", []) if item.get("id") == wanted), None)
        if detail:
            return next(item for item in layouts if item.get("part") == detail.get("part"))
    if isinstance(requested, str):
        detail = next((item for item in template_info.get("layouts", []) if item.get("id") == requested), None)
        if detail:
            return next(item for item in layouts if item.get("part") == detail.get("part"))
    mutable = dict(page)
    return _choose_layout(layouts, parts, mutable, position, has_visual, errors)


def adapt_deck(template_path: str, starting_path: str | None, pages: list[Mapping[str, Any]],
               visual_paths: Mapping[Any, str], out_path: str | Path, work_dir: str | Path) -> dict[str, Any]:
    """Merge source slides into a target template; all scientific objects stay editable."""
    if not starting_path:
        return build_deck(template_path, pages, visual_paths, out_path, work_dir=str(work_dir))
    target_parts, target_infos = _load_parts(template_path)
    source_parts, _ = _load_parts(starting_path)
    source_ct = _parse_xml(source_parts, "[Content_Types].xml")
    target_ct = _parse_xml(target_parts, "[Content_Types].xml")
    presentation_part = _presentation_part(target_parts)
    presentation = _parse_xml(target_parts, presentation_part)
    presentation_rels_name = _rels_name(presentation_part)
    presentation_rels = _parse_xml(target_parts, presentation_rels_name)
    target_inspected = inspect_deck(template_path)
    source_inspected = inspect_deck(starting_path)
    template_info = inspect_template(template_path)
    layouts = target_inspected.get("layouts", [])
    if not layouts:
        raise ValueError("target template contains no usable slide layouts")
    slide_width, slide_height = target_inspected["slide_width"], target_inspected["slide_height"]
    notes_master = _notes_master_part(target_parts, presentation_part, presentation)
    package_dir = posixpath.dirname(presentation_part)
    slide_dir = posixpath.join(package_dir, "slides")
    notes_dir = posixpath.join(package_dir, "notesSlides")
    media_dir = posixpath.join(package_dir, "media")
    next_slide_part = _next_part_number(target_parts, re.escape(slide_dir) + r"/slide(\d+)\.xml")
    next_notes_part = _next_part_number(target_parts, re.escape(notes_dir) + r"/notesSlide(\d+)\.xml")
    next_media_part = _next_part_number(target_parts, re.escape(media_dir) + r"/image(\d+)\.(?:png|jpe?g)")
    old_list = presentation.find("p:sldIdLst", {"p": P_NS})
    old_ids = []
    if old_list is not None:
        for item in old_list:
            try:
                old_ids.append(int(item.get("id", "0")))
            except ValueError:
                pass
        insertion = list(presentation).index(old_list)
        presentation.remove(old_list)
    else:
        insertion = len(presentation)
    for rel in list(presentation_rels):
        if rel.get("Type") == SLIDE_REL:
            presentation_rels.remove(rel)
    used_rids = {rel.get("Id", "") for rel in presentation_rels}
    new_list = ET.Element(_q(P_NS, "sldIdLst"))
    presentation.insert(insertion, new_list)
    next_slide_id = max([255] + old_ids) + 1
    errors: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    slide_reports = []
    media_report = []
    generated_pages = [page for page in pages if not page.get("source_slide")]
    generated_parts: dict[str, bytes] = {}
    generated_inspected: dict[str, Any] = {}
    generated_map: dict[str, str] = {}
    generated_report: dict[str, Any] = {"slides": [], "overflow": [], "media": [], "errors": []}
    if generated_pages:
        generated_path = Path(work_dir) / ("generated-new-slides-%s.pptx" % uuid.uuid4().hex[:8])
        generated_report = build_deck(template_path, generated_pages, visual_paths, generated_path, work_dir=str(work_dir))
        generated_parts, _ = _load_parts(generated_path)
        generated_inspected = inspect_deck(generated_path)
        for item in generated_report.get("slides", []):
            generated_map[str(item.get("page_id"))] = item["part"]
        overflow.extend(generated_report.get("overflow", []))
        errors.extend(generated_report.get("errors", []))
    generated_position = 0
    for position, page in enumerate(pages, 1):
        page_id = str(page.get("id", "p%02d" % position))
        is_generated = not page.get("source_slide")
        if is_generated:
            active_parts = generated_parts
            active_inspected = generated_inspected
            source_slide = generated_inspected["slides"][generated_position]
            generated_position += 1
            source_deck_path = "generated from target template"
        else:
            active_parts = source_parts
            active_inspected = source_inspected
            source_number = int(page["source_slide"])
            if source_number < 1 or source_number > len(source_inspected.get("slides", [])):
                raise ValueError("page %s has invalid source_slide %s" % (page_id, source_number))
            source_slide = source_inspected["slides"][source_number - 1]
            source_deck_path = starting_path
        source_part = source_slide["part"]
        source_root = _parse_xml(active_parts, source_part)
        source_has_visual = bool(source_slide.get("images")) or any(shape.tag in {_q(P_NS, "pic"), _q(P_NS, "graphicFrame")} for shape in _top_shapes(source_root))
        target_layout = _select_target_layout(layouts, target_parts, template_info, page, position - 1,
                                               source_has_visual or bool(page.get("visual")), errors)
        if is_generated:
            adapted_root = copy.deepcopy(source_root)
            _disable_autofit(adapted_root)
            adapt_report = {"placeholders": [], "text_fit": [], "overflow": [], "layout_fallbacks": [],
                            "scaled_shapes": [], "content_preserved": True, "extra_frame": None,
                            "source_scientific_texts": _scientific_texts(source_root),
                            "final_scientific_texts": _scientific_texts(adapted_root)}
        else:
            adapted_root, adapt_report, _ = _adapt_root(
                source_root, active_inspected, source_slide, target_parts, presentation, target_layout,
                template_info, page, position, slide_width, slide_height)
            overflow.extend(adapt_report.get("overflow", []))
        target_slide_part = posixpath.join(slide_dir, "slide%d.xml" % next_slide_part)
        next_slide_part += 1
        importer = _Importer(active_parts, target_parts, _parse_xml(active_parts, "[Content_Types].xml"), target_ct,
                             "p%02d" % position)
        importer.mapping[source_part] = target_slide_part
        target_parts[target_slide_part] = _xml_bytes(adapted_root)
        _ensure_override(target_ct, target_slide_part, SLIDE_CONTENT_TYPE)
        slide_rels_root = ET.Element(_q(REL_NS, "Relationships"))
        source_rels = _relationship_list(active_parts, source_part)
        for rel in source_rels:
            rel_type = rel.get("Type", "")
            if rel_type in (LAYOUT_REL, NOTES_SLIDE_REL):
                continue
            new_rel = _e(slide_rels_root, REL_NS, "Relationship", Id=rel.get("Id"),
                         Type=rel_type, Target=rel.get("Target"), TargetMode=rel.get("TargetMode") or None)
            if rel.get("TargetMode") != "External":
                old_target = _resolve_target(source_part, rel.get("Target", ""))
                if old_target not in active_parts:
                    slide_rels_root.remove(new_rel)
                    errors.append({"page_id": page_id, "slide": position, "stage": "relationship",
                                   "message": "missing related part " + old_target})
                    continue
                new_target = importer.copy_part(old_target)
                new_rel.set("Target", _relative_target(target_slide_part, new_target))
        used_slide_rids = {rel.get("Id", "") for rel in slide_rels_root}
        layout_rid = _next_rid(used_slide_rids)
        used_slide_rids.add(layout_rid)
        _new_relationship(slide_rels_root, layout_rid, LAYOUT_REL, _relative_target(target_slide_part, target_layout["part"]))
        # An explicitly requested additional source visual is contained, never stretched.
        if not is_generated and visual_paths.get(page.get("id")):
            image_path = visual_paths[page.get("id")]
            try:
                image_data = Path(image_path).read_bytes()
                image_format, pixel_width, pixel_height = _image_size(image_data)
                extension = "png" if image_format == "png" else "jpg"
                media_part = posixpath.join(media_dir, "image%d.%s" % (next_media_part, extension))
                next_media_part += 1
                target_parts[media_part] = image_data
                _ensure_media_type(target_ct, media_part, extension, "image/png" if extension == "png" else "image/jpeg")
                image_rid = _next_rid(used_slide_rids)
                used_slide_rids.add(image_rid)
                _new_relationship(slide_rels_root, image_rid, IMAGE_REL, _relative_target(target_slide_part, media_part))
                frame = adapt_report.get("extra_frame") or {"x": int(slide_width * 0.52), "y": int(slide_height * 0.22),
                                                           "cx": int(slide_width * 0.42), "cy": int(slide_height * 0.62)}
                image_geometry = _fit_image(frame, pixel_width, pixel_height)
                _picture(_shape_tree(adapted_root), _next_shape_id(adapted_root), "Source Visual %d" % position,
                         image_rid, image_geometry)
                target_parts[target_slide_part] = _xml_bytes(adapted_root)
                media_report.append({"page_id": page_id, "slide": position, "part": media_part,
                                     "width": pixel_width, "height": pixel_height, "frame": frame,
                                     "geometry": image_geometry, "aspect_ratio_preserved": True})
            except (OSError, ValueError) as exc:
                errors.append({"page_id": page_id, "slide": position, "stage": "image", "message": str(exc)})
        notes_part = posixpath.join(notes_dir, "notesSlide%d.xml" % next_notes_part)
        next_notes_part += 1
        notes_text = str(page.get("notes") or source_slide.get("notes") or "")
        target_parts[notes_part] = _notes_slide(notes_text)
        notes_rels = []
        if notes_master:
            notes_rels.append(("rId1", NOTES_MASTER_REL, _relative_target(notes_part, notes_master)))
        notes_rels.append(("rId%d" % (2 if notes_master else 1), SLIDE_REL, _relative_target(notes_part, target_slide_part)))
        target_parts[_rels_name(notes_part)] = _relationships_xml(notes_rels)
        _ensure_override(target_ct, notes_part, NOTES_CONTENT_TYPE)
        notes_rid = _next_rid(used_slide_rids)
        _new_relationship(slide_rels_root, notes_rid, NOTES_SLIDE_REL, _relative_target(target_slide_part, notes_part))
        target_parts[_rels_name(target_slide_part)] = _xml_bytes(slide_rels_root, REL_NS)
        presentation_rid = _next_rid(used_rids)
        used_rids.add(presentation_rid)
        _new_relationship(presentation_rels, presentation_rid, SLIDE_REL, _relative_target(presentation_part, target_slide_part))
        slide_id = _e(new_list, P_NS, "sldId", id=str(next_slide_id))
        slide_id.set(_q(R_NS, "id"), presentation_rid)
        next_slide_id += 1
        report = {"page_id": page_id, "slide": position, "part": target_slide_part,
                  "edit_mode": "generated" if is_generated else "adapt", "source_slide": page.get("source_slide"),
                  "source_deck": source_deck_path, "source_part": source_part,
                  "layout": target_layout.get("name", ""), "layout_part": target_layout["part"],
                  "notes_part": notes_part, "notes": notes_text, "texts": _content_texts(adapted_root),
                  "placeholders": adapt_report.get("placeholders", []),
                  "layout_fallbacks": adapt_report.get("layout_fallbacks", []),
                  "content_preserved": adapt_report.get("content_preserved", True),
                  "text_changes": adapt_report.get("text_changes", []),
                  "source_scientific_texts": adapt_report.get("source_scientific_texts", []),
                  "final_scientific_texts": adapt_report.get("final_scientific_texts", []),
                  "text_fit": adapt_report.get("text_fit", []),
                  "scaled_shapes": adapt_report.get("scaled_shapes", []),
                  "imported_parts": importer.copied,
                  "imported_part_count": len(importer.copied)}
        slide_reports.append(report)
    target_parts[presentation_part] = _xml_bytes(presentation)
    target_parts[presentation_rels_name] = _xml_bytes(presentation_rels, REL_NS)
    target_parts["[Content_Types].xml"] = _xml_bytes(target_ct, CT_NS)
    _update_app_properties(target_parts, len(pages))
    _write_package(out_path, target_parts, target_infos)
    media_report.extend(generated_report.get("media", []))
    return {"slides": slide_reports, "slide_width": slide_width, "slide_height": slide_height,
            "template_base": template_path, "starting_deck": starting_path,
            "overflow": overflow, "media": media_report, "preservation": slide_reports,
            "errors": errors, "writer": "stdlib OPC import + target-layout adaptation"}
