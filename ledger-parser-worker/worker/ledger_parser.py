import re
from datetime import datetime, timezone
from typing import Any

import pdfplumber

SCHEMA_VERSION = "building_ledger.v1"
EXTRACTOR_NAME = "ledger-parser-worker"
EXTRACTOR_VERSION = "0.1.0"

KNOWN_LEDGER_TYPES = {
    "EXCLUSIVE",
    "TITLE",
    "GENERAL",
    "MULTI_FAMILY",
    "SUMMARY_TITLE",
    "DORMITORY",
}


class LedgerParseError(Exception):
    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code


def parse_building_ledger_pdf(
    pdf_path: str,
    file_id: str,
    ledger_type: str | None = None,
    address_road: str | None = None,
    address_detail: str | None = None,
    violation: bool | None = None,
) -> dict[str, Any]:
    raw_pages = _extract_raw_pages(pdf_path)
    full_text = "\n".join(page["text"] for page in raw_pages).strip()
    if not full_text:
        raise LedgerParseError("PDF_TEXT_LAYER_MISSING", "PDF text layer is empty")

    warnings: list[str] = []
    detected_ledger_type = _detect_ledger_type(full_text, ledger_type)
    if detected_ledger_type is None:
        warnings.append("LEDGER_TYPE_UNDETECTED")

    identity = _parse_identity(full_text)
    if not identity.get("road_address") and not identity.get("jibun_address"):
        warnings.append("ADDRESS_UNPARSEABLE")

    owners = _parse_owners(full_text)
    if not owners:
        warnings.append("OWNER_TABLE_UNPARSEABLE")

    changes = _parse_change_lines(full_text)
    if not changes:
        warnings.append("CHANGE_TABLE_UNPARSEABLE")

    facts = {
        "identity": identity,
        "unit": _parse_unit(full_text, address_detail),
        "owners": owners,
        "changes": changes,
        "title": _parse_title_facts(full_text),
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "extractor": {
            "name": EXTRACTOR_NAME,
            "version": EXTRACTOR_VERSION,
            "parsed_at": datetime.now(timezone.utc).isoformat(),
        },
        "document": {
            "document_type": "LEDGER",
            "ledger_type": ledger_type,
            "detected_ledger_type": detected_ledger_type,
            "source_file_id": file_id,
        },
        "source": {
            "nest_address_road": address_road,
            "nest_address_detail": address_detail,
        },
        "facts": facts,
        "signals": {
            "violation": {
                "is_violation": violation,
                "source": "detect_violation_from_pdf" if violation is not None else None,
                "source_file_id": file_id if violation is not None else None,
            }
        },
        "raw": {
            "pages": raw_pages,
        },
        "parse_quality": {
            "status": "READY",
            "warnings": warnings,
            "missing_expected_sections": _missing_sections(facts),
        },
    }


def _extract_raw_pages(pdf_path: str) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for index, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            pages.append({
                "page_number": index,
                "text": text,
                "tables": page.extract_tables() or [],
                "rects": [_serialize_rect(rect) for rect in page.rects],
            })
    return pages


def _serialize_rect(rect: dict[str, Any]) -> dict[str, Any]:
    return {
        "x0": rect.get("x0"),
        "x1": rect.get("x1"),
        "top": rect.get("top"),
        "bottom": rect.get("bottom"),
        "non_stroking_color": rect.get("non_stroking_color"),
    }


def _detect_ledger_type(text: str, ledger_type: str | None) -> str | None:
    if ledger_type in KNOWN_LEDGER_TYPES:
        return ledger_type

    normalized = re.sub(r"\s+", "", text)
    candidates = [
        ("SUMMARY_TITLE", ["총괄표제부"]),
        ("EXCLUSIVE", ["전유부", "집합건축물대장(전유"]),
        ("TITLE", ["표제부", "집합건축물대장(표제"]),
        ("GENERAL", ["일반건축물대장", "일반건축물"]),
        ("MULTI_FAMILY", ["다가구"]),
        ("DORMITORY", ["기숙사"]),
    ]
    for value, keywords in candidates:
        if any(keyword in normalized for keyword in keywords):
            return value
    return None


def _parse_identity(text: str) -> dict[str, Any]:
    return {
        "jibun_address": _find_after_label(text, ["대지위치", "대지 위치"]),
        "road_address": _find_after_label(text, ["도로명주소", "도로명 주소"]),
        "building_name": _find_after_label(text, ["건물명칭", "건물 명칭", "명칭"]),
    }


def _parse_unit(text: str, address_detail: str | None) -> dict[str, Any]:
    ho = _first_match(text, [r"(\d{1,4}\s*호)", r"호명칭\s*([^\n]+)"])
    dong = _first_match(text, [r"(\d{1,4}\s*동)", r"동명칭\s*([^\n]+)"])
    floor = _first_match(text, [r"(\d{1,3}\s*층)", r"층별\s*([^\n]+)"])
    return {
        "dong": _clean_token(dong),
        "ho": _clean_token(ho),
        "floor": _clean_token(floor),
        "requested_detail": address_detail,
    }


def _parse_owners(text: str) -> list[dict[str, Any]]:
    owners: list[dict[str, Any]] = []
    for line in _interesting_lines(text, ["소유자", "공유자", "지분"]):
        owners.append({"raw": line})
    return owners


def _parse_change_lines(text: str) -> list[dict[str, Any]]:
    keywords = ["변동", "변경", "위반", "해제", "증축", "용도변경", "무단", "위법", "양성화"]
    return [{"raw": line} for line in _interesting_lines(text, keywords)]


def _parse_title_facts(text: str) -> dict[str, Any]:
    return {
        "main_use": _find_after_label(text, ["주용도", "주 용도"]),
        "structure": _find_after_label(text, ["구조"]),
        "approval_date": _first_match(
            text,
            [r"사용승인일\s*([0-9.\-]+)", r"사용승인\s*([0-9.\-]+)"],
        ),
    }


def _missing_sections(facts: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    if not facts["identity"].get("road_address") and not facts["identity"].get("jibun_address"):
        missing.append("identity.address")
    if not facts["owners"]:
        missing.append("owners")
    if not facts["changes"]:
        missing.append("changes")
    return missing


def _find_after_label(text: str, labels: list[str]) -> str | None:
    for label in labels:
        match = re.search(rf"{re.escape(label)}\s*[:：]?\s*([^\n]+)", text)
        if match:
            return _clean_token(match.group(1))
    return None


def _first_match(text: str, patterns: list[str]) -> str | None:
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return _clean_token(match.group(1))
    return None


def _interesting_lines(text: str, keywords: list[str]) -> list[str]:
    lines: list[str] = []
    for line in text.splitlines():
        cleaned = _clean_token(line)
        if cleaned and any(keyword in cleaned for keyword in keywords):
            lines.append(cleaned)
    return lines


def _clean_token(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = re.sub(r"\s+", " ", value).strip(" :：\t")
    return cleaned or None
