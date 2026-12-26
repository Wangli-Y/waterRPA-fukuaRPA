"""Bounded pure-Python data model for the floating virtual profile keypad."""

from __future__ import annotations

import copy
import json
import math
import uuid
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .json_safety import loads_bounded_json
from .task_model import config_bool

VIRTUAL_KEYPAD_SCHEMA_VERSION = 1

MIN_KEYPAD_ROWS = 1
MAX_KEYPAD_ROWS = 6
DEFAULT_KEYPAD_ROWS = 2

MIN_KEYPAD_COLS = 1
MAX_KEYPAD_COLS = 8
DEFAULT_KEYPAD_COLS = 4

MAX_KEYPAD_PAGES = 12
MAX_KEYPAD_LABEL_LEN = 24
MAX_KEYPAD_PAGE_NAME_LEN = 20

MIN_KEYPAD_OPACITY = 40
MAX_KEYPAD_OPACITY = 100
DEFAULT_KEYPAD_OPACITY = 95

MIN_KEYPAD_WIDTH = 120
MIN_KEYPAD_HEIGHT = 80
MAX_KEYPAD_COORD = 32768
MAX_KEYPAD_DIMENSION = 16384

MAX_VIRTUAL_KEYPAD_JSON_BYTES = 128 * 1024

KEYPAD_GRID_PRESETS: tuple[tuple[str, int, int], ...] = (
    ("2×3", 2, 3),
    ("2×4", 2, 4),
    ("3×3", 3, 3),
    ("1×6", 1, 6),
    ("6×1", 6, 1),
)

KEYPAD_ACCENT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("default", "默认"),
    ("blue", "蓝色"),
    ("green", "绿色"),
    ("amber", "琥珀"),
    ("red", "红色"),
    ("purple", "紫色"),
    ("teal", "青色"),
)

VALID_KEYPAD_ACCENTS = frozenset(key for key, _label in KEYPAD_ACCENT_OPTIONS)


def _clamp_int(value: object, default: int, low: int, high: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        numeric = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if not math.isfinite(numeric):
        return default
    return max(low, min(high, int(round(numeric))))


def _clean_text(value: object, max_len: int) -> str:
    return str(value or "").strip()[:max_len]


def empty_slot() -> dict[str, str]:
    """Return a fresh empty keypad slot dictionary."""
    return {"profile_id": "", "label": "", "accent": "default"}


def normalize_accent(value: object) -> str:
    """Normalize an accent key into one of the supported theme palette names."""
    key = str(value or "default").strip().lower()
    return key if key in VALID_KEYPAD_ACCENTS else "default"


def normalize_slot(raw: object) -> dict[str, str]:
    """Normalize a raw keypad slot mapping."""
    if not isinstance(raw, Mapping):
        return empty_slot()
    return {
        "profile_id": _clean_text(raw.get("profile_id", ""), 128),
        "label": _clean_text(raw.get("label", ""), MAX_KEYPAD_LABEL_LEN),
        "accent": normalize_accent(raw.get("accent", "default")),
    }


def normalize_geometry(raw: object) -> dict[str, int] | None:
    """Normalize persisted keypad window geometry or return None if invalid."""
    if not isinstance(raw, Mapping):
        return None
    values: dict[str, int] = {}
    for key in ("x", "y", "width", "height"):
        val = raw.get(key)
        if isinstance(val, bool) or val is None:
            return None
        try:
            numeric = float(val)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(numeric):
            return None
        values[key] = int(round(numeric))
    if values["width"] < MIN_KEYPAD_WIDTH or values["height"] < MIN_KEYPAD_HEIGHT:
        return None
    return {
        "x": max(-MAX_KEYPAD_COORD, min(MAX_KEYPAD_COORD, values["x"])),
        "y": max(-MAX_KEYPAD_COORD, min(MAX_KEYPAD_COORD, values["y"])),
        "width": max(MIN_KEYPAD_WIDTH, min(MAX_KEYPAD_DIMENSION, values["width"])),
        "height": max(MIN_KEYPAD_HEIGHT, min(MAX_KEYPAD_DIMENSION, values["height"])),
    }


def _default_page(index: int, slot_count: int) -> dict[str, Any]:
    return {
        "page_id": uuid.uuid4().hex,
        "name": f"第 {index + 1} 页",
        "slots": [empty_slot() for _ in range(slot_count)],
    }


def default_virtual_keypad_config(
    profile_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """Build the initial 2×4 keypad config prefilled with up to 8 profiles."""
    rows = DEFAULT_KEYPAD_ROWS
    cols = DEFAULT_KEYPAD_COLS
    slot_count = rows * cols
    page = _default_page(0, slot_count)
    seen: set[str] = set()
    slot_idx = 0
    for raw_id in profile_ids:
        profile_id = _clean_text(raw_id, 128)
        if not profile_id or profile_id in seen:
            continue
        seen.add(profile_id)
        page["slots"][slot_idx] = {
            "profile_id": profile_id,
            "label": "",
            "accent": "default",
        }
        slot_idx += 1
        if slot_idx >= slot_count:
            break
    return {
        "schema_version": VIRTUAL_KEYPAD_SCHEMA_VERSION,
        "rows": rows,
        "cols": cols,
        "active_page_index": 0,
        "opacity_percent": DEFAULT_KEYPAD_OPACITY,
        "auto_hide_on_run": False,
        "locked": False,
        "geometry": None,
        "pages": [page],
    }


def normalize_virtual_keypad_config(raw: object) -> dict[str, Any]:
    """Normalize untrusted QSettings JSON or mapping into a bounded config."""
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped or len(stripped) > MAX_VIRTUAL_KEYPAD_JSON_BYTES:
            return default_virtual_keypad_config()
        try:
            raw = loads_bounded_json(
                stripped,
                max_bytes=MAX_VIRTUAL_KEYPAD_JSON_BYTES,
                label="虚拟按键面板配置",
            )
        except (TypeError, ValueError):
            return default_virtual_keypad_config()
    if not isinstance(raw, Mapping):
        return default_virtual_keypad_config()

    rows = _clamp_int(raw.get("rows"), DEFAULT_KEYPAD_ROWS, MIN_KEYPAD_ROWS, MAX_KEYPAD_ROWS)
    cols = _clamp_int(raw.get("cols"), DEFAULT_KEYPAD_COLS, MIN_KEYPAD_COLS, MAX_KEYPAD_COLS)
    slot_count = rows * cols

    raw_pages = raw.get("pages")
    pages: list[dict[str, Any]] = []
    seen_page_ids: set[str] = set()
    if isinstance(raw_pages, Sequence) and not isinstance(
        raw_pages, (str, bytes, bytearray)
    ):
        for page_index, raw_page in enumerate(list(raw_pages)[:MAX_KEYPAD_PAGES]):
            if not isinstance(raw_page, Mapping):
                continue
            page_id = _clean_text(raw_page.get("page_id", ""), 64)
            if not page_id or page_id in seen_page_ids:
                page_id = uuid.uuid4().hex
            seen_page_ids.add(page_id)
            name = _clean_text(raw_page.get("name", ""), MAX_KEYPAD_PAGE_NAME_LEN)
            if not name:
                name = f"第 {page_index + 1} 页"
            raw_slots = raw_page.get("slots")
            slots: list[dict[str, str]] = []
            if isinstance(raw_slots, Sequence) and not isinstance(
                raw_slots, (str, bytes, bytearray)
            ):
                for raw_slot in list(raw_slots)[:slot_count]:
                    slots.append(normalize_slot(raw_slot))
            while len(slots) < slot_count:
                slots.append(empty_slot())
            pages.append(
                {
                    "page_id": page_id,
                    "name": name,
                    "slots": slots,
                }
            )
    if not pages:
        pages = [_default_page(0, slot_count)]

    active_page_index = _clamp_int(
        raw.get("active_page_index"), 0, 0, len(pages) - 1
    )
    opacity_percent = _clamp_int(
        raw.get("opacity_percent"),
        DEFAULT_KEYPAD_OPACITY,
        MIN_KEYPAD_OPACITY,
        MAX_KEYPAD_OPACITY,
    )
    return {
        "schema_version": VIRTUAL_KEYPAD_SCHEMA_VERSION,
        "rows": rows,
        "cols": cols,
        "active_page_index": active_page_index,
        "opacity_percent": opacity_percent,
        "auto_hide_on_run": config_bool(raw.get("auto_hide_on_run", False)),
        "locked": config_bool(raw.get("locked", False)),
        "geometry": normalize_geometry(raw.get("geometry")),
        "pages": pages,
    }


def serialize_virtual_keypad_config(config: object) -> str:
    """Serialize normalized keypad config into compact UTF-8 JSON for QSettings."""
    normalized = normalize_virtual_keypad_config(config)
    return json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))


def resize_virtual_keypad_grid(
    config: Mapping[str, Any], rows: int, cols: int
) -> dict[str, Any]:
    """Resize grid dimensions while preserving existing bindings row-major."""
    updated = normalize_virtual_keypad_config(config)
    new_rows = _clamp_int(rows, updated["rows"], MIN_KEYPAD_ROWS, MAX_KEYPAD_ROWS)
    new_cols = _clamp_int(cols, updated["cols"], MIN_KEYPAD_COLS, MAX_KEYPAD_COLS)
    new_count = new_rows * new_cols
    updated["rows"] = new_rows
    updated["cols"] = new_cols
    for page in updated["pages"]:
        slots = [copy.deepcopy(slot) for slot in page["slots"][:new_count]]
        while len(slots) < new_count:
            slots.append(empty_slot())
        page["slots"] = slots
    return updated


def swap_page_slots(
    config: Mapping[str, Any], page_index: int, index_a: int, index_b: int
) -> dict[str, Any]:
    """Swap two slots on the given page when both indices are valid and distinct."""
    updated = normalize_virtual_keypad_config(config)
    if not 0 <= page_index < len(updated["pages"]):
        return updated
    slots = updated["pages"][page_index]["slots"]
    if (
        index_a == index_b
        or not 0 <= index_a < len(slots)
        or not 0 <= index_b < len(slots)
    ):
        return updated
    slots[index_a], slots[index_b] = slots[index_b], slots[index_a]
    return updated


def add_keypad_page(
    config: Mapping[str, Any], name: str = ""
) -> tuple[dict[str, Any], int]:
    """Append an empty page up to MAX_KEYPAD_PAGES and return (config, index)."""
    updated = normalize_virtual_keypad_config(config)
    if len(updated["pages"]) >= MAX_KEYPAD_PAGES:
        return updated, updated["active_page_index"]
    new_index = len(updated["pages"])
    slot_count = updated["rows"] * updated["cols"]
    page = _default_page(new_index, slot_count)
    cleaned = _clean_text(name, MAX_KEYPAD_PAGE_NAME_LEN)
    if cleaned:
        page["name"] = cleaned
    updated["pages"].append(page)
    updated["active_page_index"] = new_index
    return updated, new_index


def rename_keypad_page(
    config: Mapping[str, Any], page_index: int, name: str
) -> dict[str, Any]:
    """Rename the specified page if the index is valid and name is non-empty."""
    updated = normalize_virtual_keypad_config(config)
    cleaned = _clean_text(name, MAX_KEYPAD_PAGE_NAME_LEN)
    if 0 <= page_index < len(updated["pages"]) and cleaned:
        updated["pages"][page_index]["name"] = cleaned
    return updated


def delete_keypad_page(config: Mapping[str, Any], page_index: int) -> dict[str, Any]:
    """Delete a page unless it is the last remaining page."""
    updated = normalize_virtual_keypad_config(config)
    if len(updated["pages"]) <= 1 or not 0 <= page_index < len(updated["pages"]):
        return updated
    del updated["pages"][page_index]
    updated["active_page_index"] = min(
        updated["active_page_index"], len(updated["pages"]) - 1
    )
    if page_index < updated["active_page_index"]:
        updated["active_page_index"] -= 1
    updated["active_page_index"] = max(0, updated["active_page_index"])
    return updated


def move_keypad_page(
    config: Mapping[str, Any], page_index: int, delta: int
) -> tuple[dict[str, Any], int]:
    """Move a page up (-1) or down (+1) and keep active_page_index synced."""
    updated = normalize_virtual_keypad_config(config)
    pages = updated["pages"]
    if not 0 <= page_index < len(pages) or delta == 0:
        return updated, page_index
    target_index = max(0, min(len(pages) - 1, page_index + delta))
    if target_index == page_index:
        return updated, page_index
    page = pages.pop(page_index)
    pages.insert(target_index, page)
    active = updated["active_page_index"]
    if active == page_index:
        updated["active_page_index"] = target_index
    elif page_index < active <= target_index:
        updated["active_page_index"] = active - 1
    elif target_index <= active < page_index:
        updated["active_page_index"] = active + 1
    return updated, target_index


def resolve_slot_display(
    slot: Mapping[str, Any], profile_names_by_id: Mapping[str, str]
) -> dict[str, str]:
    """Compute live display text, state, and tooltip for a single keypad slot."""
    normalized = normalize_slot(slot)
    profile_id = normalized["profile_id"]
    label = normalized["label"]
    accent = normalized["accent"]

    if not profile_id:
        return {
            "state": "empty",
            "profile_id": "",
            "profile_name": "",
            "display_text": "空位",
            "tooltip": "空按键（右键绑定方案）",
            "accent": accent,
        }

    profile_name = str(profile_names_by_id.get(profile_id, "") or "")
    if not profile_name:
        return {
            "state": "missing",
            "profile_id": profile_id,
            "profile_name": "",
            "display_text": f"{label}（已删除）" if label else "方案已删除",
            "tooltip": "绑定的方案已删除，右键重新绑定或清空",
            "accent": accent,
        }

    display_text = label or profile_name
    tooltip = f"点击运行方案：{profile_name}"
    if label and label != profile_name:
        tooltip += f"\n（简称：{label}）"
    return {
        "state": "ready",
        "profile_id": profile_id,
        "profile_name": profile_name,
        "display_text": display_text,
        "tooltip": tooltip,
        "accent": accent,
    }
