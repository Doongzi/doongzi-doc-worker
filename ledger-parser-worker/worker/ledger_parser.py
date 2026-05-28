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

    identity = _parse_identity(full_text, raw_pages)
    if not identity.get("address_road") and not identity.get("address_jibun"):
        warnings.append("ADDRESS_UNPARSEABLE")

    owners = _parse_owners(full_text, raw_pages)
    if not owners:
        warnings.append("OWNER_TABLE_UNPARSEABLE")

    changes = _parse_change_lines(full_text, raw_pages)
    if not changes:
        warnings.append("CHANGE_TABLE_UNPARSEABLE")

    unit = _parse_unit(full_text, address_detail, raw_pages, identity)
    facts = {
        "identity": identity,
        "unit": unit,
        "owners": owners,
        "changes": changes,
        "title": _parse_title_facts(full_text, unit),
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


def _parse_header_values(text: str) -> dict[str, str | None]:
    match = re.search(
        r"건물ID\s+고유번호\s+명칭\s+호명칭\s*\n"
        r"(?P<building_id>\d{8,})\s+(?P<ledger_number>[0-9-]+)\s*\n"
        r"(?P<unit_name>[0-9A-Za-z가-힣-]+)",
        text,
    )
    if not match:
        return {}
    return {
        "building_id": _clean_token(match.group("building_id")),
        "ledger_number": _clean_token(match.group("ledger_number")),
        "unit_name": _clean_token(match.group("unit_name")),
    }


def _parse_addresses(text: str) -> tuple[str | None, str | None]:
    road_address = _extract_road_address(text)
    address_block = re.search(
        r"대지위치\s+지번\s+도로명주소\s*\n(?P<line1>[^\n]+)\n(?P<line2>[^\n]+)",
        text,
    )
    jibun = None
    if address_block:
        line1 = _clean_token(address_block.group("line1"))
        line2 = _clean_token(address_block.group("line2"))
        if line2 and re.match(r"^\d", line2):
            jibun = line2
        elif line1 and re.match(r"^\d", line1):
            jibun = line1
        road_address = road_address or _extract_road_address(line1 or "")
    if jibun is None:
        jibun = _first_match(text, [r"\n(\d+(?:-\d+)?(?:외\d+필지)?)\n"])
    return _clean_token(jibun), _clean_token(road_address)


def _extract_road_address(text: str) -> str | None:
    province_pattern = (
        r"서울특별시|부산광역시|대구광역시|인천광역시|광주광역시|대전광역시|"
        r"울산광역시|세종특별자치시|경기도|강원특별자치도|충청북도|충청남도|"
        r"전북특별자치도|전라남도|경상북도|경상남도|제주특별자치도|"
        r"서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|"
        r"전북|전남|경북|경남|제주"
    )
    road_pattern = re.compile(
        rf"((?:{province_pattern}).*?(?:로\s*\d*\s*길|로|길)\s*\d+(?:-\d+)?(?:\([^)]+\))?)"
    )
    starts = [match.start() for match in re.finditer(province_pattern, text)]
    for start in reversed(starts):
        match = road_pattern.match(text[start:])
        if match:
            return _clean_token(match.group(1))
    return None


def _find_building_name(raw_pages: list[dict[str, Any]]) -> str | None:
    for row in _iter_table_rows(raw_pages):
        cells = [_clean_token(_cell(row, index)) for index in range(len(row))]
        if cells and "명칭" in (cells[-1] or ""):
            return None
    return None


def _find_exclusive_unit_row(raw_pages: list[dict[str, Any]]) -> list[Any] | None:
    for row in _iter_table_rows(raw_pages):
        if len(row) < 4:
            continue
        floor = _cell(row, 0)
        structure = _cell(row, 1)
        use = _cell(row, 2)
        area = _cell(row, 3)
        if not floor or not structure or not use or _to_float(area) is None:
            continue
        if _is_exclusive_unit_header_row(row):
            continue
        return row
    return None


def _is_exclusive_unit_header_row(row: list[Any]) -> bool:
    first_four = [_cell(row, index) or "" for index in range(4)]
    compact = [re.sub(r"\s+", "", cell) for cell in first_four]
    return (
        compact[0] == "층별"
        or compact[1] in ("구조", "※구조")
        or compact[2] == "용도"
        or compact[3] in ("면적(㎡)", "면적")
    )


def _parse_owner_from_exclusive_table(raw_pages: list[dict[str, Any]]) -> dict[str, Any] | None:
    rows = list(_iter_table_rows(raw_pages))
    for index, row in enumerate(rows):
        if len(row) < 8:
            continue
        name = _cell(row, 4)
        address = _cell(row, 5)
        share = _cell(row, 6)
        changed_at = _cell(row, 7)
        if not name or not share or not re.search(r"\d+\s*/\s*\d+", share):
            continue

        next_row = rows[index + 1] if index + 1 < len(rows) else []
        registration_no = _cell(next_row, 4)
        change_reason = _cell(next_row, 7)
        raw = " ".join(
            part
            for part in [name, address, share, changed_at, registration_no, change_reason]
            if part
        )
        return {
            "name": name,
            "address": address,
            "registration_no_masked": _mask_registration_no(registration_no or ""),
            "share": share,
            "changed_at": changed_at,
            "change_reason": change_reason,
            "evidence_ref": "raw.pages[].tables",
            "raw": raw,
        }
    return None


def _parse_change_history_from_text(text: str) -> list[dict[str, Any]]:
    section_match = re.search(r"변동사항\s+그밖의기재사항\s*(.+?)297㎜", text, re.S)
    if not section_match:
        section_match = re.search(r"변동사항\s*(.+?)297㎜", text, re.S)
    if not section_match:
        return []

    lines = [
        _clean_token(line)
        for line in section_match.group(1).splitlines()
        if _clean_token(line)
    ]
    changes: list[dict[str, Any]] = []
    current_date: str | None = None
    current_parts: list[str] = []

    def flush() -> None:
        nonlocal current_date, current_parts
        if current_date and current_parts:
            content = " ".join(current_parts)
            if _is_change_header_line(content):
                current_date = None
                current_parts = []
                return
            keywords = [
                keyword
                for keyword in ["변경", "증축", "용도변경", "위반", "무단", "양성화", "신축"]
                if keyword in content
            ]
            changes.append({
                "changed_at": current_date,
                "content": content,
                "keywords": keywords,
                "evidence_ref": f"facts.changes[{len(changes)}].raw",
                "raw": f"{current_date} {content}",
            })
        current_date = None
        current_parts = []

    for line in lines:
        if _is_change_header_line(line):
            continue
        match = re.match(r"(?P<date>\d{4}[.\-]\d{1,2}[.\-]\d{1,2}\.?)\s*(?P<body>.*)", line)
        if match:
            flush()
            current_date = match.group("date").rstrip(".")
            body = _clean_token(match.group("body"))
            current_parts = [body] if body else []
        elif current_date:
            current_parts.append(line)
    flush()
    return changes


def _iter_table_rows(raw_pages: list[dict[str, Any]]):
    for page in raw_pages:
        tables = page.get("tables")
        if not isinstance(tables, list):
            continue
        for table in tables:
            if not isinstance(table, dict):
                continue
            rows = table.get("rows")
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, list):
                    yield row


def _cell(row: list[Any] | None, index: int) -> str | None:
    if row is None or index >= len(row):
        return None
    value = row[index]
    if value is None:
        return None
    return _clean_token(str(value).replace("\n", " "))


def _to_float(value: str | None) -> float | None:
    if not value:
        return None
    match = re.search(r"\d+(?:,\d{3})*(?:\.\d+)?", value)
    if not match:
        return None
    return float(match.group(0).replace(",", ""))


def _format_ho(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = _clean_token(value)
    if not cleaned:
        return None
    if re.fullmatch(r"\d{1,5}", cleaned):
        return f"{cleaned}호"
    if "호" in cleaned:
        return cleaned
    return None


def _extract_ho(text: str | None) -> str | None:
    if not text:
        return None
    match = re.search(r"(\d{1,5})\s*호", text)
    if match:
        return f"{match.group(1).lstrip('0') or '0'}호"
    return None


def _extract_dong(text: str | None) -> str | None:
    if not text:
        return None
    match = re.search(r"([A-Za-z가-힣0-9]{1,10})\s*동", text)
    if match:
        return f"{match.group(1)}동"
    return None


def _contains_any_compact(text: str, keywords: list[str]) -> bool:
    compact = re.sub(r"\s+", "", text)
    return any(re.sub(r"\s+", "", keyword) in compact for keyword in keywords)


def _is_change_header_line(text: str | None) -> bool:
    if not text:
        return True
    compact = re.sub(r"[\s,.()]+", "", text)
    return any(
        header == compact or header in compact
        for header in [
            "성명명칭변동일자",
            "변동원인",
            "변동사항",
            "변동일변동내용및원인",
            "변동일변동내용민원인",
            "변동내용및원인",
            "이하여백",
        ]
    )


def _parse_identity(text: str, raw_pages: list[dict[str, Any]]) -> dict[str, Any]:
    header = _parse_header_values(text)
    address_jibun, address_road = _parse_addresses(text)
    unit_name = header.get("unit_name") or _first_match(
        text,
        [r"호명칭\s*\n?([0-9A-Za-z가-힣-]+)", r"(\d{1,5}\s*호)"],
    )
    return {
        "building_id": header.get("building_id")
        or _find_after_label(text, ["건물ID", "건물 ID"]),
        "ledger_number": header.get("ledger_number")
        or _find_after_label(text, ["고유번호", "건축물고유번호"]),
        "building_name": _find_building_name(raw_pages)
        or _find_after_label(text, ["건물명칭", "건물 명칭"]),
        "unit_name": unit_name,
        "address_jibun": address_jibun,
        "address_road": address_road,
        "jibun_address": address_jibun,
        "road_address": address_road,
    }


def _parse_unit(
    text: str,
    address_detail: str | None,
    raw_pages: list[dict[str, Any]],
    identity: dict[str, Any],
) -> dict[str, Any]:
    row = _find_exclusive_unit_row(raw_pages)
    ho = _format_ho(identity.get("unit_name")) or _extract_ho(address_detail)
    dong = _extract_dong(address_detail)
    floor = _cell(row, 0) or _first_match(text, [r"(\d{1,3}\s*층)"])
    structure = _cell(row, 1) or _find_after_label(text, ["구조"])
    main_use = _cell(row, 2) or _find_after_label(text, ["주용도", "주 용도"])
    exclusive_area = _to_float(_cell(row, 3)) or _first_number_after_label(
        text, ["전유면적", "면적"]
    )
    return {
        "dong": _clean_token(dong),
        "ho": _clean_token(ho),
        "floor": _clean_token(floor),
        "structure": structure,
        "main_use": main_use,
        "exclusive_area_m2": exclusive_area,
        "requested_detail": address_detail,
    }


def _parse_owners(text: str, raw_pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    table_owner = _parse_owner_from_exclusive_table(raw_pages)
    if table_owner:
        return [table_owner]

    owners: list[dict[str, Any]] = []
    for line in _interesting_lines(text, ["소유자", "공유자", "지분"]):
        if _contains_any_compact(
            line,
            ["소유자현황", "성명(명칭)", "주민(법인)등록번호", "소유권지분"],
        ):
            continue
        owners.append({
            "name": None,
            "address": None,
            "registration_no_masked": _mask_registration_no(line),
            "share": _first_match(line, [r"(\d+\s*/\s*\d+)"]),
            "changed_at": _first_match(line, [r"(\d{4}[.\-]\d{1,2}[.\-]\d{1,2})"]),
            "change_reason": None,
            "evidence_ref": f"facts.owners[{len(owners)}].raw",
            "raw": line,
        })
    return owners


def _parse_change_lines(text: str, _raw_pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    table_changes = _parse_change_history_from_text(text)
    if table_changes:
        return table_changes

    keywords = ["변동", "변경", "위반", "해제", "증축", "용도변경", "무단", "위법", "양성화"]
    changes: list[dict[str, Any]] = []
    for line in _interesting_lines(text, keywords):
        changed_at = _first_match(line, [r"(\d{4}[.\-]\d{1,2}[.\-]\d{1,2})"])
        if not changed_at or _is_change_header_line(line):
            continue
        changes.append({
            "changed_at": changed_at,
            "content": line,
            "keywords": [keyword for keyword in keywords if keyword in line],
            "evidence_ref": f"facts.changes[{len(changes)}].raw",
            "raw": line,
        })
    return changes


def _parse_title_facts(text: str, unit: dict[str, Any]) -> dict[str, Any]:
    main_use = _find_after_label(text, ["주용도", "주 용도"]) or unit.get("main_use")
    structure = _find_after_label(text, ["구조"]) or unit.get("structure")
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
