#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BBox = Tuple[float, float, float, float]


SECTION_COLUMNS: Dict[str, List[str]] = {
    "표제부(1동의 건물의 표시)": [
        "표시번호",
        "접수",
        "소재지번,건물명칭 및 번호",
        "건물내역",
        "등기원인 및 기타사항",
    ],
    "표제부(건물의 표시)": [
        "표시번호",
        "접수",
        "소재지번 및 건물번호",
        "건물내역",
        "등기원인 및 기타사항",
    ],
    "표제부(토지의 표시)": [
        "표시번호",
        "접수",
        "소재지번",
        "지목",
        "면적",
        "등기원인 및 기타사항",
    ],
    "표제부(대지권의 목적인 토지의 표시)": [
        "표시번호",
        "소재지번",
        "지목",
        "면적",
        "등기원인 및 기타사항",
    ],
    "표제부(전유부분의 건물의 표시)": [
        "표시번호",
        "접수",
        "건물번호",
        "건물내역",
        "등기원인 및 기타사항",
    ],
    "표제부(대지권의 표시)": [
        "표시번호",
        "대지권종류",
        "대지권비율",
        "등기원인 및 기타사항",
    ],
    "갑구(소유권에 관한 사항)": [
        "순위번호",
        "등기목적",
        "접수",
        "등기원인",
        "권리자 및 기타사항",
    ],
    "을구(소유권 이외의 권리에 관한 사항)": [
        "순위번호",
        "등기목적",
        "접수",
        "등기원인",
        "권리자 및 기타사항",
    ],
    "공동담보목록": [
        "일련번호",
        "부동산에 관한 권리의 표시",
        "관할등기소명",
        "순위번호",
        "기타사항/생성원인",
        "기타사항/변경소멸",
    ],
    "매매목록": [
        "일련번호",
        "부동산의 표시",
        "순위번호",
        "예비란/등기원인",
        "예비란/경정원인",
    ],
}

SCHEMA_SECTION_DEFAULT = {
    "schema_pyojebu_building": "표제부(1동의 건물의 표시)",
    "schema_pyojebu_building_general": "표제부(건물의 표시)",
    "schema_pyojebu_land_only": "표제부(토지의 표시)",
    "schema_pyojebu_land_purpose": "표제부(대지권의 목적인 토지의 표시)",
    "schema_pyojebu_private": "표제부(전유부분의 건물의 표시)",
    "schema_pyojebu_land_right": "표제부(대지권의 표시)",
    "schema_gab_eul": "갑구(소유권에 관한 사항)",
    "schema_common_collateral": "공동담보목록",
    "schema_sale_list": "매매목록",
}


# OCR 오인식 문자 치환 테이블
# 새 케이스 추가 시 여기에만 한 줄 추가하면 됨
# (셀 텍스트 저장 전처리 + 매칭 정규화 양쪽에 자동 적용)
_OCR_CHAR_FIXES: list[tuple[str, str]] = [
    ("丑", "표"),   # 한자 → 한글
    ("フ}", "가"),  # 가타카나 フ + } 가 주소의 "가"로 오인식
]


def clean_ocr_text(text: str) -> str:
    """실제 저장되는 셀 텍스트에서 OCR 오인식 문자를 보정합니다.
    NFKC 정규화 전에 치환해야 가타카나·한자 등이 변형되기 전에 잡을 수 있습니다."""
    s = text or ""
    for wrong, correct in _OCR_CHAR_FIXES:
        s = s.replace(wrong, correct)
    return unicodedata.normalize("NFKC", s)


def normalize_for_match(text: str) -> str:
    s = clean_ocr_text(text)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.lower()
    # 자간 띄어쓰기 오류 (매칭용)
    s = s.replace("제 부", "제부")
    s = s.replace("기 타 사 항", "기타사항")
    s = s.replace("등 기 목 적", "등기목적")
    s = s.replace("건 물 내 역", "건물내역")
    s = s.replace("건 물 번 호", "건물번호")
    s = s.replace("대 지 권", "대지권")
    s = s.replace("목 록", "목록")
    s = s.replace("매 매", "매매")
    s = s.replace("예 비 란", "예비란")
    s = s.replace("부 동 산", "부동산")
    s = s.replace("관할등기소명", "관할등기소명")
    s = re.sub(r"[\[\]【】(){}<>]", "", s)
    s = re.sub(r"[^0-9a-z가-힣/]+", "", s)
    return s


def sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


@dataclass
class Cell:
    cell_index: int
    bbox: BBox
    text: str
    canceled: bool
    canceled_lines: List[Dict[str, Any]]
    is_header: bool


def parse_page_table_from_path(path: Path) -> Tuple[int, int]:
    m = re.search(r"page_(\d+)[/\\]table_(\d+)_merged\.json$", str(path))
    if not m:
        return (10**9, 10**9)
    return (int(m.group(1)), int(m.group(2)))


def load_cells(merged_path: Path) -> List[Cell]:
    obj = json.loads(merged_path.read_text(encoding="utf-8"))
    out: List[Cell] = []
    for c in obj.get("cells", []):
        b = c.get("bbox", [0, 0, 0, 0])
        if not isinstance(b, list) or len(b) != 4:
            continue
        out.append(
            Cell(
                cell_index=int(c.get("cell_index", -1)),
                bbox=(float(b[0]), float(b[1]), float(b[2]), float(b[3])),
                text=str(c.get("text", "")).strip(),
                canceled=bool(c.get("canceled", False)),
                canceled_lines=c.get("canceled_lines", []) if isinstance(c.get("canceled_lines", []), list) else [],
                is_header=bool(c.get("is_header", False)),
            )
        )
    return out


def group_rows(cells: List[Cell], y_tol: float = 3.0) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for c in sorted(cells, key=lambda x: (x.bbox[1], x.bbox[0])):
        y = c.bbox[1]
        placed = False
        for r in rows:
            if abs(y - r["y"]) <= y_tol:
                r["cells"].append(c)
                n = len(r["cells"])
                r["y"] = (r["y"] * (n - 1) + y) / n
                placed = True
                break
        if not placed:
            rows.append({"y": y, "cells": [c]})

    for r in rows:
        r["cells"] = sorted(r["cells"], key=lambda x: x.bbox[0])
    return rows


def detect_section_name(raw_text: str) -> Optional[str]:
    t = normalize_for_match(raw_text)
    if not t:
        return None
    if "매매목록" in t:
        return "매매목록"
    if "공동담보목록" in t:
        return "공동담보목록"
    if "대지권의목적인토지의표시" in t:
        return "표제부(대지권의 목적인 토지의 표시)"
    if "대지권의표시" in t:
        return "표제부(대지권의 표시)"
    if "전유부분의건물의표시" in t:
        return "표제부(전유부분의 건물의 표시)"
    if "1동의건물의표시" in t:
        return "표제부(1동의 건물의 표시)"
    if "토지의표시" in t:
        return "표제부(토지의 표시)"
    if "건물의표시" in t:
        return "표제부(건물의 표시)"
    if "갑구" in t and "소유권에관한사항" in t:
        return "갑구(소유권에 관한 사항)"
    if "을구" in t and "소유권이외의권리에관한사항" in t:
        return "을구(소유권 이외의 권리에 관한 사항)"
    if "갑구" in t:
        return "갑구(소유권에 관한 사항)"
    if "을구" in t:
        return "을구(소유권 이외의 권리에 관한 사항)"
    # 표제부 header OCR 깨짐 대응
    if "표제부" in t and "건물의표시" in t:
        return "표제부(1동의 건물의 표시)"
    return None


def row_text_join(row: Dict[str, Any]) -> str:
    return " ".join([c.text for c in row["cells"] if c.text]).strip()


def is_section_header_row(row: Dict[str, Any]) -> Optional[str]:
    cells = row["cells"]
    if not cells:
        return None
    txt = row_text_join(row)
    cand = detect_section_name(txt)
    if cand and (len(cells) == 1 or sum(1 for c in cells if c.is_header) >= 1):
        return cand
    return None


def build_header_boxes_from_row(cells: List[Cell], n_cols: int) -> List[BBox]:
    s = sorted(cells, key=lambda c: c.bbox[0])
    s = s[:n_cols]
    return [c.bbox for c in s]


def detect_schema(rows: List[Dict[str, Any]], idx: int, current_section: Optional[str]) -> Optional[Dict[str, Any]]:
    row = rows[idx]
    joined = normalize_for_match(row_text_join(row))
    next_joined = normalize_for_match(row_text_join(rows[idx + 1])) if idx + 1 < len(rows) else ""

    # 매매목록 2단 헤더
    if (
        "일련번호" in joined
        and "부동산의표시" in joined
        and "순위번호" in joined
        and "예비란" in joined
        and ("등기원인" in next_joined and "경정원인" in next_joined)
    ):
        cols = SECTION_COLUMNS["매매목록"]
        top = sorted(row["cells"], key=lambda c: c.bbox[0])
        sub = sorted(rows[idx + 1]["cells"], key=lambda c: c.bbox[0])
        if len(top) >= 4 and len(sub) >= 2:
            boxes = [top[0].bbox, top[1].bbox, top[2].bbox, sub[0].bbox, sub[1].bbox]
        else:
            boxes = build_header_boxes_from_row(row["cells"], len(cols))
        raw_headers = [c.text for c in top] + [c.text for c in sub]
        return {
            "schema": "schema_sale_list",
            "section": "매매목록",
            "columns": cols,
            "boxes": boxes,
            "raw_headers": raw_headers,
            "consumed": 2,
        }

    # 공동담보목록 2단 헤더
    if (
        "일련번호" in joined
        and "부동산에관한권리의표시" in joined
        and "관할등기소명" in joined
        and "순위번호" in joined
        and "기타사항" in joined
        and ("생성원인" in next_joined or "변경/소멸" in next_joined or "변경소멸" in next_joined)
    ):
        cols = SECTION_COLUMNS["공동담보목록"]
        top = sorted(row["cells"], key=lambda c: c.bbox[0])
        sub = sorted(rows[idx + 1]["cells"], key=lambda c: c.bbox[0])
        if len(top) >= 5 and len(sub) >= 2:
            boxes = [top[0].bbox, top[1].bbox, top[2].bbox, top[3].bbox, sub[0].bbox, sub[1].bbox]
        else:
            boxes = build_header_boxes_from_row(row["cells"], len(cols))
        raw_headers = [c.text for c in top] + [c.text for c in sub]
        return {
            "schema": "schema_common_collateral",
            "section": "공동담보목록",
            "columns": cols,
            "boxes": boxes,
            "raw_headers": raw_headers,
            "consumed": 2,
        }

    # 일반 1단 헤더
    rules = [
        (
            "schema_pyojebu_land_purpose",
            ["표시번호", "소재지번", "지목", "면적", "등기원인및기타사항"],
            "표제부(대지권의 목적인 토지의 표시)",
        ),
        (
            "schema_pyojebu_land_only",
            ["표시번호", "접수", "소재지번", "지목", "면적", "등기원인및기타사항"],
            "표제부(토지의 표시)",
        ),
        (
            "schema_pyojebu_land_right",
            ["표시번호", "대지권종류", "대지권비율", "등기원인및기타사항"],
            "표제부(대지권의 표시)",
        ),
        (
            "schema_pyojebu_private",
            ["표시번호", "접수", "건물번호", "건물내역", "등기원인및기타사항"],
            "표제부(전유부분의 건물의 표시)",
        ),
        (
            "schema_pyojebu_building_general",
            ["표시번호", "접수", "소재지번및건물번호", "건물내역", "등기원인및기타사항"],
            "표제부(건물의 표시)",
        ),
        (
            "schema_pyojebu_building",
            ["표시번호", "접수", "소재지번", "건물내역", "등기원인및기타사항"],
            "표제부(1동의 건물의 표시)",
        ),
        (
            "schema_gab_eul",
            ["순위번호", "등기목적", "접수", "등기원인", "권리자및기타사항"],
            current_section if current_section in ["갑구(소유권에 관한 사항)", "을구(소유권 이외의 권리에 관한 사항)"] else "갑구(소유권에 관한 사항)",
        ),
    ]

    best: Optional[Dict[str, Any]] = None
    for schema_name, keys, sec_name in rules:
        hit = sum(1 for k in keys if k in joined)
        need = max(2, int(len(keys) * 0.6))
        if hit < need:
            continue

        if schema_name == "schema_gab_eul":
            cols = SECTION_COLUMNS[sec_name]
        else:
            cols = SECTION_COLUMNS[SCHEMA_SECTION_DEFAULT[schema_name]]
        boxes = build_header_boxes_from_row(row["cells"], len(cols))
        raw_headers = [c.text for c in sorted(row["cells"], key=lambda c: c.bbox[0])]
        cand = {
            "schema": schema_name,
            "section": sec_name,
            "columns": cols,
            "boxes": boxes,
            "raw_headers": raw_headers,
            "consumed": 1,
            "score": hit / len(keys),
        }
        if best is None or cand["score"] > best["score"]:
            best = cand

    if best is None:
        return None
    best.pop("score", None)
    return best


def x_overlap(a: BBox, b: BBox) -> float:
    ax1, _, ax2, _ = a
    bx1, _, bx2, _ = b
    return max(0.0, min(ax2, bx2) - max(ax1, bx1))


def map_cells_to_columns(row_cells: List[Cell], col_boxes: List[BBox]) -> Dict[int, List[Cell]]:
    buckets: Dict[int, List[Cell]] = {i: [] for i in range(len(col_boxes))}
    for cell in row_cells:
        best_i = 0
        best_s = -1.0
        cw = max(1.0, cell.bbox[2] - cell.bbox[0])
        cx = (cell.bbox[0] + cell.bbox[2]) / 2.0
        for i, cb in enumerate(col_boxes):
            ov = x_overlap(cell.bbox, cb)
            score = ov / cw
            if score > best_s:
                best_s = score
                best_i = i
        if best_s <= 0.01:
            best_i = min(range(len(col_boxes)), key=lambda i: abs(cx - ((col_boxes[i][0] + col_boxes[i][2]) / 2.0)))
        buckets[best_i].append(cell)
    for i in buckets:
        buckets[i] = sorted(buckets[i], key=lambda c: (c.bbox[1], c.bbox[0]))
    return buckets


def norm_line(s: str) -> str:
    return normalize_for_match(s)


def split_active_canceled(text_all: str, canceled_lines: List[Dict[str, Any]]) -> Tuple[str, str]:
    all_lines = [ln.strip() for ln in text_all.splitlines() if ln.strip()]
    canceled_raw = [str(it.get("text", "")).strip() for it in canceled_lines if str(it.get("text", "")).strip()]
    canceled_norm = {norm_line(t) for t in canceled_raw if norm_line(t)}

    if not canceled_norm:
        return text_all.strip(), ""

    canceled_out: List[str] = []
    active_out: List[str] = []
    for ln in all_lines:
        norm_ln = norm_line(ln)
        if norm_ln in canceled_norm:
            canceled_out.append(ln)
        else:
            # build_cell_text가 여러 OCR 서브블록을 한 줄로 합친 경우:
            # canceled_norm 토큰들을 순서대로 제거했을 때 잔여분이 없으면 canceled
            remaining = norm_ln
            for cn in sorted(canceled_norm, key=len, reverse=True):
                if cn:
                    remaining = remaining.replace(cn, "", 1)
            if remaining == "":
                canceled_out.append(ln)
            else:
                active_out.append(ln)

    if not canceled_out and canceled_raw:
        canceled_out = canceled_raw

    if not active_out and not canceled_out and text_all.strip():
        active_out = [text_all.strip()]

    return "\n".join(active_out).strip(), "\n".join(canceled_out).strip()


def build_row_status(fields: Dict[str, Dict[str, Any]]) -> str:
    effective = []
    for v in fields.values():
        if v["text_all"] or v["text_canceled"]:
            effective.append(v)
    if not effective:
        return "active"
    c = sum(1 for v in effective if v["canceled"])
    if c == 0:
        return "active"
    if c == len(effective):
        return "canceled"
    return "partial"


def append_multiline_text(base: str, add: str) -> str:
    base = (base or "").strip()
    add = (add or "").strip()
    if not add:
        return base
    if not base:
        return add
    base_lines = [x.strip() for x in base.splitlines() if x.strip()]
    add_lines = [x.strip() for x in add.splitlines() if x.strip()]
    for ln in add_lines:
        if ln not in base_lines:
            base_lines.append(ln)
    return "\n".join(base_lines).strip()


def merge_continuation_into_prev(
    prev_row: Dict[str, Any],
    curr_data: Dict[str, Dict[str, Any]],
    curr_cell_indices: List[int],
) -> None:
    for col, cur in curr_data.items():
        if col not in prev_row["data"]:
            prev_row["data"][col] = {
                "text_all": "",
                "text_active": "",
                "text_canceled": "",
                "canceled": False,
            }
        dst = prev_row["data"][col]
        dst["text_all"] = append_multiline_text(dst.get("text_all", ""), cur.get("text_all", ""))
        dst["text_active"] = append_multiline_text(dst.get("text_active", ""), cur.get("text_active", ""))
        dst["text_canceled"] = append_multiline_text(dst.get("text_canceled", ""), cur.get("text_canceled", ""))
        dst["canceled"] = bool(dst.get("canceled", False) or cur.get("canceled", False))

    src = prev_row.get("source", {})
    merged = sorted(set((src.get("cell_indices", []) or []) + [x for x in curr_cell_indices if x >= 0]))
    src["cell_indices"] = merged
    prev_row["source"] = src
    prev_row["row_status"] = build_row_status(prev_row["data"])


def parse_section_meta_row(current_section: Optional[Dict[str, Any]], row: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    if not current_section:
        return None
    sec_name = current_section["section"]["name"]
    if sec_name not in {"공동담보목록", "매매목록"}:
        return None

    cells = sorted(row["cells"], key=lambda c: c.bbox[0])
    if len(cells) < 2:
        return None

    key_norm = normalize_for_match(cells[0].text)
    val = "\n".join([c.text for c in cells[1:] if c.text]).strip()
    if not val:
        return None

    if "목록번호" in key_norm:
        return ("목록번호", val)
    if sec_name == "매매목록" and "거래가액" in key_norm:
        return ("거래가액", val)
    return None


def start_section(sections: List[Dict[str, Any]], section_name: str, raw_text: str) -> Dict[str, Any]:
    sec = {
        "section": {
            "name": section_name,
            "raw_section_text": raw_text.strip(),
        },
        "columns": [],
        "raw_header_texts": [],
        "rows": [],
        "section_meta": {},
        "_schema": None,
        "_column_boxes": [],
        "_next_row_index": 0,
    }
    sections.append(sec)
    return sec


def copy_section_schema_context(dst: Dict[str, Any], src: Dict[str, Any]) -> None:
    dst["columns"] = list(src.get("columns", []))
    dst["raw_header_texts"] = list(src.get("raw_header_texts", []))
    dst["_schema"] = src.get("_schema")
    dst["_column_boxes"] = list(src.get("_column_boxes", []))


def finalize_sections(sections: List[Dict[str, Any]]) -> None:
    for s in sections:
        s.pop("_schema", None)
        s.pop("_column_boxes", None)
        s.pop("_next_row_index", None)
        if not s.get("section_meta"):
            s.pop("section_meta", None)


def convert(merged_dir: Path, document_id: str) -> Dict[str, Any]:
    files = sorted(merged_dir.rglob("table_*_merged.json"), key=parse_page_table_from_path)
    sections: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None

    for f in files:
        page_idx, table_idx = parse_page_table_from_path(f)
        rows = group_rows(load_cells(f), y_tol=3.0)
        i = 0

        while i < len(rows):
            row = rows[i]

            # 1) section header
            sec_name = is_section_header_row(row)
            if sec_name:
                raw = row_text_join(row)
                if current and current["section"]["name"] == sec_name and len(current["rows"]) > 0:
                    # 같은 섹션이 다음 페이지에 반복된 경우(연속)
                    if not current["section"].get("raw_section_text"):
                        current["section"]["raw_section_text"] = raw
                else:
                    current = start_section(sections, sec_name, raw)
                i += 1
                continue

            # 2) 공동담보목록 메타 행(목록번호)
            meta_kv = parse_section_meta_row(current, row)
            if meta_kv:
                key, value = meta_kv
                if key == "목록번호":
                    # 공동담보목록/매매목록은 목록번호 단위로 하위 섹션 분리
                    existing = str(current["section_meta"].get("목록번호", "")).strip()
                    if current["rows"] and (not existing or existing != value):
                        new_sec = start_section(
                            sections,
                            current["section"]["name"],
                            current["section"].get("raw_section_text", ""),
                        )
                        copy_section_schema_context(new_sec, current)
                        current = new_sec
                current["section_meta"][key] = value
                i += 1
                continue

            # 3) header row detect
            header_info = detect_schema(rows, i, current["section"]["name"] if current else None)
            if header_info:
                target_section = header_info["section"]
                if current is None:
                    current = start_section(sections, target_section, "")
                elif current["section"]["name"] != target_section:
                    # 스키마가 다른 새 구역이면 새 섹션 시작
                    current = start_section(sections, target_section, "")

                current["columns"] = header_info["columns"]
                current["raw_header_texts"] = header_info["raw_headers"]
                current["_column_boxes"] = header_info["boxes"]
                current["_schema"] = header_info["schema"]
                i += int(header_info["consumed"])
                continue

            # 4) data row
            if current is None or not current.get("_column_boxes"):
                i += 1
                continue

            col_boxes: List[BBox] = current["_column_boxes"]
            columns: List[str] = current["columns"]
            buckets = map_cells_to_columns(row["cells"], col_boxes)

            data: Dict[str, Dict[str, Any]] = {}
            used_cell_indices: List[int] = []
            non_empty_any = False

            for ci, col_name in enumerate(columns):
                cells = buckets.get(ci, [])
                used_cell_indices.extend([c.cell_index for c in cells])
                text_all = "\n".join([clean_ocr_text(c.text) for c in cells if c.text]).strip()
                canceled_lines: List[Dict[str, Any]] = []
                canceled_flag = False
                for c in cells:
                    if c.canceled:
                        canceled_flag = True
                    canceled_lines.extend(
                        [{**cl, "text": clean_ocr_text(str(cl.get("text", "")))} for cl in c.canceled_lines]
                    )

                text_active, text_canceled = split_active_canceled(text_all, canceled_lines)
                canceled = canceled_flag or bool(text_canceled)

                if text_all or text_active or text_canceled:
                    non_empty_any = True

                data[col_name] = {
                    "text_all": text_all,
                    "text_active": text_active,
                    "text_canceled": text_canceled,
                    "canceled": canceled,
                }

            if not non_empty_any:
                i += 1
                continue

            # 페이지 넘어간 이어지는 행 처리:
            # 순위번호/표시번호/일련번호(없으면 첫 컬럼)가 공란이면 직전 row의 continuation으로 병합.
            id_candidates = ["순위번호", "표시번호", "일련번호"]
            key_col = next((k for k in id_candidates if k in columns), columns[0] if columns else None)
            key_text = data.get(key_col, {}).get("text_all", "").strip() if key_col else ""
            has_payload = any(data.get(cn, {}).get("text_all", "").strip() for cn in columns if cn != key_col)
            if key_col and key_text == "" and has_payload and current["rows"]:
                merge_continuation_into_prev(
                    prev_row=current["rows"][-1],
                    curr_data=data,
                    curr_cell_indices=used_cell_indices,
                )
                i += 1
                continue

            row_obj = {
                "row_index": int(current["_next_row_index"]),
                "row_status": build_row_status(data),
                "source": {
                    "page_index": page_idx,
                    "table_index": table_idx,
                    "cell_indices": sorted(set([x for x in used_cell_indices if x >= 0])),
                },
                "data": data,
            }
            current["rows"].append(row_obj)
            current["_next_row_index"] += 1
            i += 1

    finalize_sections(sections)

    return {
        "document_id": document_id,
        "source_merged_dir": str(merged_dir),
        "sections": sections,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Convert merged cell OCR JSONs to final registry JSON structure.")
    ap.add_argument("--merged-dir", required=True, help="e.g. test/surya/opencv_run_004/merged")
    ap.add_argument("--out", required=True, help="output final json path")
    ap.add_argument("--document-id", default="doc_generated", help="document id")
    args = ap.parse_args()

    merged_dir = Path(args.merged_dir)
    if not merged_dir.exists():
        raise FileNotFoundError(f"merged dir not found: {merged_dir}")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    final_obj = convert(merged_dir=merged_dir, document_id=args.document_id)
    out_path.write_text(json.dumps(final_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] wrote {out_path}")


if __name__ == "__main__":
    main()
