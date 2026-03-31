from __future__ import annotations

import re
from dataclasses import dataclass

_SPACE_RE = re.compile(r"\s+")
_PARENS_RE = re.compile(r"\s*\([^)]*\)")
_ROAD_BASE_RE = re.compile(
    r"^(.*?(?:\ub300\ub85c|\ub85c|\uae38)\s*\d+(?:-\d+)?)(?:\s+(.*))?$"
)
_JIBEON_BASE_RE = re.compile(
    r"^(.*?(?:\ub3d9|\uc74d|\uba74|\ub9ac)\s*\d+(?:-\d+)?)(?:\s+(.*))?$"
)
_DONG_RE = re.compile(r"(?P<value>\uc81c?\s*[0-9A-Za-z\uac00-\ud7a3-]+)\s*\ub3d9")
_FLOOR_RE = re.compile(
    r"(?P<value>\uc9c0\ud558\s*\d+|B\s*\d+|\uc81c?\s*\d+)\s*\uce35",
    re.IGNORECASE,
)
_HO_RE = re.compile(r"(?P<value>\uc81c?\s*[0-9A-Za-z-]+)\s*\ud638")
_UNIT_TOKEN_RE = re.compile(r"^[0-9A-Za-z-]{1,10}$")
_RAW_DETAIL_HINT_RE = re.compile(
    r"(\ub3d9|\uce35|\ud638|\uc9c0\ud558|[Bb]\s*\d|\d)"
)


@dataclass(frozen=True)
class _ParsedDetail:
    dong: str | None = None
    floor: str | None = None
    ho: str | None = None
    raw_text: str | None = None


def build_registry_search_address(
    address_road: str,
    address_detail: str | None,
) -> str:
    base_address, suffix = _split_base_and_suffix(address_road)
    explicit_detail = _parse_detail_text(address_detail, allow_raw_fallback=True)
    suffix_detail = _parse_detail_text(suffix, allow_raw_fallback=False)

    dong = explicit_detail.dong or suffix_detail.dong
    floor = explicit_detail.floor or suffix_detail.floor
    ho = explicit_detail.ho or suffix_detail.ho

    if dong or floor or ho:
        detail_text = _format_detail(dong=dong, floor=floor, ho=ho)
    else:
        detail_text = explicit_detail.raw_text

    if detail_text:
        return f"{base_address} {detail_text}".strip()
    return base_address


def _split_base_and_suffix(address_road: str) -> tuple[str, str]:
    normalized = _normalize_text(address_road)
    for pattern in (_ROAD_BASE_RE, _JIBEON_BASE_RE):
        match = pattern.match(normalized)
        if match:
            return match.group(1).strip(), (match.group(2) or "").strip()
    return normalized, ""


def _parse_detail_text(
    text: str | None,
    *,
    allow_raw_fallback: bool,
) -> _ParsedDetail:
    normalized = _normalize_text(text)
    if not normalized:
        return _ParsedDetail()

    working = normalized

    dong_match = _DONG_RE.search(working)
    dong = _normalize_named_value(dong_match.group("value")) if dong_match else None
    if dong_match:
        working = _remove_match(working, dong_match)

    floor_match = _FLOOR_RE.search(working)
    floor = _normalize_floor_value(floor_match.group("value")) if floor_match else None
    if floor_match:
        working = _remove_match(working, floor_match)

    ho_match = _HO_RE.search(working)
    ho = _normalize_named_value(ho_match.group("value")) if ho_match else None
    if ho_match:
        working = _remove_match(working, ho_match)

    leftovers = [token for token in _SPACE_RE.split(working.strip()) if token]
    if not ho and leftovers:
        candidate = leftovers[-1]
        if _looks_like_unit_token(candidate) and (dong or floor or allow_raw_fallback):
            ho = _normalize_named_value(candidate)

    if dong or floor or ho:
        return _ParsedDetail(dong=dong, floor=floor, ho=ho)

    if allow_raw_fallback and _looks_like_raw_detail_text(normalized):
        return _ParsedDetail(raw_text=normalized)
    return _ParsedDetail()


def _format_detail(dong: str | None, floor: str | None, ho: str | None) -> str:
    parts: list[str] = []
    if dong:
        parts.append(f"{dong}\ub3d9")
    if floor:
        parts.append(f"{floor}\uce35")
    if ho:
        parts.append(f"{ho}\ud638")
    return " ".join(parts)


def _normalize_text(text: str | None) -> str:
    if not text:
        return ""
    cleaned = _PARENS_RE.sub(" ", text)
    cleaned = cleaned.replace(",", " ")
    return _SPACE_RE.sub(" ", cleaned).strip()


def _normalize_named_value(value: str) -> str:
    compact = _SPACE_RE.sub("", value)
    if compact.startswith("\uc81c"):
        compact = compact[1:]
    return compact


def _normalize_floor_value(value: str) -> str:
    compact = _normalize_named_value(value)
    lower = compact.lower()
    if lower.startswith("b") and compact[1:].isdigit():
        return f"B{compact[1:]}"
    if compact.startswith("\uc9c0\ud558"):
        return f"\uc9c0\ud558{compact.removeprefix('\uc9c0\ud558')}"
    return compact


def _remove_match(text: str, match: re.Match[str]) -> str:
    start, end = match.span()
    trimmed = f"{text[:start]} {text[end:]}"
    return _SPACE_RE.sub(" ", trimmed).strip()


def _looks_like_unit_token(token: str) -> bool:
    compact = _normalize_named_value(token)
    return bool(_UNIT_TOKEN_RE.fullmatch(compact))


def _looks_like_raw_detail_text(text: str) -> bool:
    return bool(_RAW_DETAIL_HINT_RE.search(text))
