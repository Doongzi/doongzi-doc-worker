import re
from datetime import datetime, timezone
from typing import Any

import pdfplumber

SCHEMA_VERSION = "building_ledger.v1"
EXTRACTOR_NAME = "pdfplumber"
EXTRACTOR_VERSION = pdfplumber.__version__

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
    if not identity.get("address_road") and not identity.get("address_jibun"):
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
        "common_parts": [],
        "floor_areas": [],
        "parking": None,
        "approvals": _parse_approvals(full_text),
    }
    table_count = _count_tables(raw_pages)

    return {
        "schema_version": SCHEMA_VERSION,
        "extractor": {
            "name": EXTRACTOR_NAME,
            "version": EXTRACTOR_VERSION,
            "worker": "ledger-parser-worker",
            "extracted_at": datetime.now(timezone.utc).isoformat(),
        },
        "document": {
            "document_type": "LEDGER",
            "ledger_type": ledger_type,
            "detected_ledger_type": detected_ledger_type,
            "form_name": _detect_form_name(full_text),
            "issue_date": _detect_issue_date(full_text),
            "page_count": len(raw_pages),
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
            "text_layer": True,
            "page_count": len(raw_pages),
            "table_count": table_count,
            "warnings": warnings,
            "missing_expected_sections": _missing_sections(facts),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
    }


def _extract_raw_pages(pdf_path: str) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for index, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            tables = []
            for table_index, table in enumerate(page.find_tables(), start=1):
                tables.append({
                    "id": f"p{index}.t{table_index}",
                    "bbox": list(table.bbox),
                    "rows": table.extract() or [],
                })
            pages.append({
                "page": index,
                "page_number": index,
                "width": page.width,
                "height": page.height,
                "text": text,
                "tables": tables,
                "rects": [_serialize_rect(rect) for rect in page.rects],
            })
    return pages


def _serialize_rect(rect: dict[str, Any]) -> dict[str, Any]:
    fill = rect.get("non_stroking_color")
    return {
        "bbox": [
            rect.get("x0"),
            rect.get("top"),
            rect.get("x1"),
            rect.get("bottom"),
        ],
        "fill": list(fill) if isinstance(fill, (list, tuple)) else fill,
        "x0": rect.get("x0"),
        "x1": rect.get("x1"),
        "top": rect.get("top"),
        "bottom": rect.get("bottom"),
        "non_stroking_color": fill,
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
    address_jibun = _find_after_label(text, ["대지위치", "대지 위치"])
    address_road = _find_after_label(text, ["도로명주소", "도로명 주소"])
    unit_name = _first_match(text, [r"호명칭\s*([^\n]+)", r"(\d{1,5}\s*호)"])
    return {
        "building_id": _find_after_label(text, ["고유번호", "건축물고유번호"]),
        "ledger_number": _find_after_label(text, ["건축물대장번호", "대장번호"]),
        "building_name": _find_after_label(text, ["건물명칭", "건물 명칭", "명칭"]),
        "unit_name": unit_name,
        "address_jibun": address_jibun,
        "address_road": address_road,
        "jibun_address": address_jibun,
        "road_address": address_road,
    }


def _parse_unit(text: str, address_detail: str | None) -> dict[str, Any]:
    ho = _first_match(text, [r"(\d{1,4}\s*호)", r"호명칭\s*([^\n]+)"])
    dong = _first_match(text, [r"(\d{1,4}\s*동)", r"동명칭\s*([^\n]+)"])
    floor = _first_match(text, [r"(\d{1,3}\s*층)", r"층별\s*([^\n]+)"])
    main_use = _find_after_label(text, ["주용도", "주 용도"])
    structure = _find_after_label(text, ["구조"])
    return {
        "dong": _clean_token(dong),
        "ho": _clean_token(ho),
        "floor": _clean_token(floor),
        "structure": structure,
        "main_use": main_use,
        "exclusive_area_m2": _first_number_after_label(text, ["전유면적", "면적"]),
        "requested_detail": address_detail,
    }


def _parse_owners(text: str) -> list[dict[str, Any]]:
    owners: list[dict[str, Any]] = []
    for index, line in enumerate(_interesting_lines(text, ["소유자", "공유자", "지분"]), start=1):
        owners.append({
            "name": None,
            "address": None,
            "registration_no_masked": _mask_registration_no(line),
            "share": _first_match(line, [r"(\d+\s*/\s*\d+)"]),
            "changed_at": _first_match(line, [r"(\d{4}[.\-]\d{1,2}[.\-]\d{1,2})"]),
            "change_reason": None,
            "evidence_ref": f"facts.owners[{index - 1}].raw",
            "raw": line,
        })
    return owners


def _parse_change_lines(text: str) -> list[dict[str, Any]]:
    keywords = ["변동", "변경", "위반", "해제", "증축", "용도변경", "무단", "위법", "양성화"]
    changes: list[dict[str, Any]] = []
    for index, line in enumerate(_interesting_lines(text, keywords), start=1):
        changes.append({
            "changed_at": _first_match(line, [r"(\d{4}[.\-]\d{1,2}[.\-]\d{1,2})"]),
            "content": line,
            "keywords": [keyword for keyword in keywords if keyword in line],
            "evidence_ref": f"facts.changes[{index - 1}].raw",
            "raw": line,
        })
    return changes


def _parse_title_facts(text: str) -> dict[str, Any]:
    main_use = _find_after_label(text, ["주용도", "주 용도"])
    structure = _find_after_label(text, ["구조"])
    return {
        "main_use": main_use,
        "site_area_m2": _first_number_after_label(text, ["대지면적"]),
        "total_floor_area_m2": _first_number_after_label(text, ["연면적"]),
        "building_area_m2": _first_number_after_label(text, ["건축면적"]),
        "floor_area_for_far_m2": _first_number_after_label(text, ["용적률산정용연면적"]),
        "coverage_ratio": _first_number_after_label(text, ["건폐율"]),
        "floor_area_ratio": _first_number_after_label(text, ["용적률"]),
        "main_structure": structure,
        "structure": structure,
        "roof": _find_after_label(text, ["지붕"]),
        "height_m": _first_number_after_label(text, ["높이"]),
        "floors": {
            "underground": _first_int_after_label(text, ["지하"]),
            "ground": _first_int_after_label(text, ["지상"]),
        },
        "approval_date": _first_match(
            text,
            [r"사용승인일\s*([0-9.\-]+)", r"사용승인\s*([0-9.\-]+)"],
        ),
    }


def _parse_approvals(text: str) -> dict[str, Any]:
    return {
        "approval_date": _first_match(
            text,
            [r"사용승인일\s*([0-9.\-]+)", r"사용승인\s*([0-9.\-]+)"],
        ),
    }


def _missing_sections(facts: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    if not facts["identity"].get("address_road") and not facts["identity"].get("address_jibun"):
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


def _first_number_after_label(text: str, labels: list[str]) -> float | None:
    for label in labels:
        match = re.search(rf"{re.escape(label)}\s*[:：]?\s*([0-9,]+(?:\.\d+)?)", text)
        if match:
            return float(match.group(1).replace(",", ""))
    return None


def _first_int_after_label(text: str, labels: list[str]) -> int | None:
    for label in labels:
        match = re.search(rf"{re.escape(label)}\s*[:：]?\s*(\d+)", text)
        if match:
            return int(match.group(1))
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


def _count_tables(raw_pages: list[dict[str, Any]]) -> int:
    return sum(len(page.get("tables", [])) for page in raw_pages)


def _detect_form_name(text: str) -> str | None:
    normalized = re.sub(r"\s+", "", text)
    candidates = [
        "집합건축물대장(전유부,갑)",
        "집합건축물대장(전유부)",
        "집합건축물대장(표제부)",
        "일반건축물대장",
        "총괄표제부",
    ]
    for candidate in candidates:
        if candidate in normalized:
            return candidate
    return _first_match(text, [r"((?:집합|일반|총괄)[^\n]{0,30}건축물대장[^\n]*)"])


def _detect_issue_date(text: str) -> str | None:
    return _first_match(
        text,
        [
            r"발급일\s*[:：]?\s*(\d{4}[.\-]\d{1,2}[.\-]\d{1,2})",
            r"(\d{4}[.\-]\d{1,2}[.\-]\d{1,2})\s*발급",
        ],
    )


def _mask_registration_no(text: str) -> str | None:
    match = re.search(r"\b(\d{6})-(\d{1})\d{6}\b", text)
    if not match:
        return None
    return f"{match.group(1)}-{match.group(2)}******"


def _clean_token(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = re.sub(r"\s+", " ", value).strip(" :：\t")
    return cleaned or None
