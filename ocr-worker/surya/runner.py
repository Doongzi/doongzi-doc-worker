#!/usr/bin/env python3
import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Tuple, Optional

from PIL import Image


# ---------------------------
# Surya Python API (모델 1회 로드)
# ---------------------------

def load_surya_predictors(torch_device: str):
    """
    surya DetectionPredictor + RecognitionPredictor를 한 번만 로드한다.

    환경변수(TORCH_DEVICE, CUDA_VISIBLE_DEVICES)는 surya import 전에 설정해야
    적용되므로 반드시 이 함수 안에서 import한다.

    RecognitionPredictor는 FoundationPredictor를 공유 인자로 받으므로
    Foundation → Recognition → Detection 순으로 초기화한다.
    """
    import os
    os.environ["TORCH_DEVICE"] = torch_device
    if torch_device.lower() == "cpu":
        os.environ["CUDA_VISIBLE_DEVICES"] = ""

    from surya.foundation import FoundationPredictor    # noqa: PLC0415
    from surya.recognition import RecognitionPredictor  # noqa: PLC0415
    from surya.detection import DetectionPredictor      # noqa: PLC0415

    # GPU: float16 적용
    # CPU: bfloat16 적용 (메모리 최적화)
    import torch as _torch
    from surya.common.predictor import BasePredictor  # noqa: PLC0415
    if torch_device.lower() == "cpu":
        dtype = _torch.bfloat16
    else:
        dtype = _torch.float16
    BasePredictor.torch_dtype = dtype
    FoundationPredictor.torch_dtype = dtype

    print(f"[Surya] 모델 로딩 중... (device={torch_device}, dtype={dtype})", flush=True)
    foundation_predictor = FoundationPredictor()
    rec_predictor = RecognitionPredictor(foundation_predictor)
    det_predictor = DetectionPredictor()
    print("[Surya] 모델 로딩 완료", flush=True)
    return det_predictor, rec_predictor


def _normalize_polygon(poly) -> List[List[float]]:
    """polygon 포인트를 [[x, y], ...] float 리스트로 정규화."""
    result = []
    for pt in poly:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            result.append([float(pt[0]), float(pt[1])])
        elif hasattr(pt, "x") and hasattr(pt, "y"):
            result.append([float(pt.x), float(pt.y)])
        else:
            pts = list(pt)
            result.append([float(pts[0]), float(pts[1])])
    return result


_CHUNK_SIZE = 5  # GPU 6GB 기준 안전값. OOM 시 줄이고, 여유 있으면 늘릴 것


def run_surya_api(
    det_predictor,
    rec_predictor,
    image_paths: List[Path],
) -> List[List[Dict[str, Any]]]:
    """
    이미지 목록을 _CHUNK_SIZE 단위 청크로 나눠 추론한다.

    - 모델은 호출마다 재사용 (1회 로드 유지)
    - GPU 메모리가 청크 크기에 비례하므로 이미지가 많아도 피크 메모리가 고정됨
    - recognition 내부 배치는 surya 기본값 그대로 유지

    반환: image_paths 인덱스에 대응하는 lines 리스트
    각 lines: [{"text": str, "polygon": [[x,y],...], "confidence": float|None}, ...]
    """
    import torch  # noqa: PLC0415

    all_lines: List[List[Dict[str, Any]]] = []

    for chunk_start in range(0, len(image_paths), _CHUNK_SIZE):
        chunk_paths = image_paths[chunk_start: chunk_start + _CHUNK_SIZE]
        chunk_images = [Image.open(p).convert("RGB") for p in chunk_paths]

        print(
            f"[Surya] 청크 {chunk_start // _CHUNK_SIZE + 1}/{(len(image_paths) + _CHUNK_SIZE - 1) // _CHUNK_SIZE}"
            f"  ({chunk_start + 1}~{chunk_start + len(chunk_paths)} / {len(image_paths)}장)",
            flush=True,
        )

        # det_predictor를 키워드 인자로 전달하면 RecognitionPredictor가
        # 내부에서 detection → slice → recognition(batch=32)을 일괄 처리한다.
        rec_results = rec_predictor(chunk_images, det_predictor=det_predictor)
        torch.cuda.empty_cache()  # 청크 간 단편화 메모리 반환

        for rec_result in rec_results:
            lines: List[Dict[str, Any]] = []
            for tl in (rec_result.text_lines or []):
                txt = (tl.text or "").strip()
                if not txt:
                    continue
                poly = tl.polygon
                if not (isinstance(poly, list) and len(poly) >= 4):
                    continue
                conf = getattr(tl, "confidence", None)
                lines.append({
                    "text": txt,
                    "polygon": _normalize_polygon(poly),
                    "confidence": conf,
                })
            all_lines.append(lines)

    return all_lines


# ---------------------------
# Geometry / Assignment
# ---------------------------
BBox = Tuple[float, float, float, float]  # xyxy


def poly_to_xyxy(poly: List[List[float]]) -> BBox:
    xs = [float(p[0]) for p in poly if len(p) >= 2]
    ys = [float(p[1]) for p in poly if len(p) >= 2]
    return (min(xs), min(ys), max(xs), max(ys))


def bbox_center(b: BBox) -> Tuple[float, float]:
    x1, y1, x2, y2 = b
    return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)


def contains_point(b: BBox, x: float, y: float, pad: float = 0.0) -> bool:
    x1, y1, x2, y2 = b
    return (x1 - pad) <= x <= (x2 + pad) and (y1 - pad) <= y <= (y2 + pad)


@dataclass
class TextLine:
    text: str
    bbox: BBox
    confidence: Optional[float] = None
    canceled: bool = False
    canceled_overlap: float = 0.0

    @property
    def cx(self) -> float:
        return bbox_center(self.bbox)[0]

    @property
    def cy(self) -> float:
        return bbox_center(self.bbox)[1]


def load_pp_cells(pp_cells_path: Path) -> Tuple[List[BBox], List[int]]:
    obj = json.loads(pp_cells_path.read_text(encoding="utf-8"))
    cell_box_list = obj.get("cell_box_list", []) if isinstance(obj, dict) else []
    header_cell_indices = obj.get("header_cell_indices", []) if isinstance(obj, dict) else []

    cells: List[BBox] = []
    for c in cell_box_list:
        if isinstance(c, list) and len(c) == 4:
            x1, y1, x2, y2 = map(float, c)
            cells.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))
    headers: List[int] = []
    if isinstance(header_cell_indices, list):
        max_idx = len(cells) - 1
        for v in header_cell_indices:
            if isinstance(v, int) and 0 <= v <= max_idx:
                headers.append(v)
    headers = sorted(set(headers))
    return cells, headers


def default_cancel_mask_path(tables_dir: Path, table_img_path: Path, cancel_mask_root: Optional[Path]) -> Path:
    rel = table_img_path.relative_to(tables_dir)
    page_dir = rel.parent.name
    stem = rel.stem
    base = cancel_mask_root if cancel_mask_root is not None else (tables_dir.parent / "debug")
    return base / page_dir / stem / "00_red_mask.png"


def mask_overlap_ratio(mask_img: Image.Image, bbox: BBox) -> float:
    x1, y1, x2, y2 = bbox
    w, h = mask_img.size

    xa = max(0, min(w, int(round(min(x1, x2)))))
    xb = max(0, min(w, int(round(max(x1, x2)))))
    ya = max(0, min(h, int(round(min(y1, y2)))))
    yb = max(0, min(h, int(round(max(y1, y2)))))

    if xb <= xa or yb <= ya:
        return 0.0

    roi = mask_img.crop((xa, ya, xb, yb))
    hist = roi.histogram()
    total = roi.size[0] * roi.size[1]
    if total <= 0:
        return 0.0
    masked = total - int(hist[0])
    return float(masked) / float(total)


def assign_lines_to_cells(cells: List[BBox], lines: List[TextLine], pad: float = 2.0) -> Dict[int, List[TextLine]]:
    buckets: Dict[int, List[TextLine]] = {i: [] for i in range(len(cells))}
    for ln in lines:
        cx, cy = ln.cx, ln.cy
        hit = None
        for i, cb in enumerate(cells):
            if contains_point(cb, cx, cy, pad=pad):
                hit = i
                break
        if hit is not None:
            buckets[hit].append(ln)
    return buckets


def build_cell_text(lines: List[TextLine], y_tol: float = 4.0) -> str:
    if not lines:
        return ""

    lines_sorted = sorted(lines, key=lambda l: (l.cy, l.cx))
    rows: List[List[TextLine]] = []

    for ln in lines_sorted:
        placed = False
        for row in rows:
            y_mean = sum(x.cy for x in row) / len(row)
            if abs(ln.cy - y_mean) <= y_tol:
                row.append(ln)
                placed = True
                break
        if not placed:
            rows.append([ln])

    row_texts: List[str] = []
    for row in rows:
        row = sorted(row, key=lambda l: l.bbox[0])  # x1
        sent = " ".join([r.text for r in row]).strip()
        if sent:
            row_texts.append(sent)

    return "\n".join(row_texts).strip()


# ---------------------------
# Path mapping helpers
# ---------------------------
def default_pp_cells_path(pp_cells_dir: Path, table_img_path: Path) -> Path:
    page_dir = table_img_path.parent.name  # page_000
    stem = table_img_path.stem             # table_00
    return pp_cells_dir / page_dir / f"{stem}__sub_00.json"


# ---------------------------
# Main
# ---------------------------
@dataclass
class _Todo:
    img_path: Path
    rel: Path
    pp_path: Path
    merged_path: Path
    cancel_mask_path: Path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tables-dir", type=str, required=True, help="tables 폴더 (page_xxx/table_xx.png 구조 권장)")
    ap.add_argument("--pp-cells-dir", type=str, required=True, help="pp_cells 폴더")
    ap.add_argument("--surya-out-dir", type=str, required=True, help="surya 출력 메타 경로 (Python API에서는 미사용)")
    ap.add_argument("--out-dir", type=str, required=True, help="최종 merged json 출력 폴더")
    ap.add_argument("--task-name", type=str, default="ocr_with_boxes",
                    help="(미사용) Python API 방식에서는 항상 detection+recognition 수행")
    ap.add_argument("--torch-device", type=str, default="cuda", help="surya 실행 디바이스 (기본: cuda)")
    ap.add_argument("--y-tol", type=float, default=4.0)
    ap.add_argument("--pad", type=float, default=2.0, help="셀 포함 판정시 centroid pad(px)")
    ap.add_argument("--cancel-mask-root", type=str, default="", help="말소 마스크(debug) 루트. 비우면 tables-dir 상위/debug")
    ap.add_argument("--cancel-ratio-th", type=float, default=0.03, help="line bbox 내 말소 마스크 비율 임계값")
    ap.add_argument("--overwrite", action="store_true")
    args = ap.parse_args()

    tables_dir = Path(args.tables_dir)
    pp_cells_dir = Path(args.pp_cells_dir)
    surya_out_dir = Path(args.surya_out_dir)
    out_dir = Path(args.out_dir)
    cancel_mask_root = Path(args.cancel_mask_root) if args.cancel_mask_root else None
    out_dir.mkdir(parents=True, exist_ok=True)

    table_imgs = sorted(tables_dir.rglob("*.png"))
    if not table_imgs:
        raise FileNotFoundError(f"No PNGs under: {tables_dir}")

    index: Dict[str, Any] = {
        "tables_dir": str(tables_dir),
        "pp_cells_dir": str(pp_cells_dir),
        "surya_out_dir": str(surya_out_dir),
        "out_dir": str(out_dir),
        "torch_device": args.torch_device,
        "y_tol": args.y_tol,
        "pad": args.pad,
        "cancel_ratio_th": args.cancel_ratio_th,
        "cancel_mask_root": str(cancel_mask_root) if cancel_mask_root else str(tables_dir.parent / "debug"),
        "items": [],
    }

    # --- Phase 1: 처리 대상 수집 ---
    todo_list: List[_Todo] = []
    for img_path in table_imgs:
        rel = img_path.relative_to(tables_dir)
        merged_path = out_dir / rel.with_suffix("").with_name(rel.stem + "_merged.json")
        merged_path.parent.mkdir(parents=True, exist_ok=True)

        if merged_path.exists() and not args.overwrite:
            index["items"].append({"table_image": str(img_path), "merged_json": str(merged_path), "skipped": True})
            continue

        pp_path = default_pp_cells_path(pp_cells_dir, img_path)
        if not pp_path.exists():
            index["items"].append({"table_image": str(img_path), "error": f"pp_cells not found: {pp_path}"})
            continue

        cancel_mask_path = default_cancel_mask_path(tables_dir, img_path, cancel_mask_root)
        todo_list.append(_Todo(
            img_path=img_path,
            rel=rel,
            pp_path=pp_path,
            merged_path=merged_path,
            cancel_mask_path=cancel_mask_path,
        ))

    if not todo_list:
        print("[INFO] 처리할 이미지 없음 (모두 skip됐거나 pp_cells 누락)")
        (out_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[OK] {out_dir / 'index.json'}")
        return

    # --- Phase 2: 모델 1회 로드 + 배치 추론 ---
    print(f"[Surya] {len(todo_list)}개 이미지 배치 처리 시작 (chunk={_CHUNK_SIZE})", flush=True)
    det_predictor, rec_predictor = load_surya_predictors(args.torch_device)

    all_raw_lines = run_surya_api(
        det_predictor,
        rec_predictor,
        [t.img_path for t in todo_list],
    )

    del det_predictor, rec_predictor
    print("[Surya] 배치 추론 완료, 모델 메모리 해제", flush=True)

    # --- Phase 3: 결과 처리 + JSON 저장 ---
    for todo, raw_lines in zip(todo_list, all_raw_lines):
        img_path = todo.img_path

        cancel_mask_img = None
        if todo.cancel_mask_path.exists():
            cancel_mask_img = Image.open(todo.cancel_mask_path).convert("L")

        lines: List[TextLine] = []
        for it in raw_lines:
            poly = it.get("polygon")
            if not (isinstance(poly, list) and len(poly) >= 4):
                continue
            b = poly_to_xyxy(poly)
            canceled_overlap = 0.0
            canceled = False
            if cancel_mask_img is not None:
                canceled_overlap = mask_overlap_ratio(cancel_mask_img, b)
                canceled = canceled_overlap >= float(args.cancel_ratio_th)
            lines.append(TextLine(
                text=str(it.get("text", "")).strip(),
                bbox=b,
                confidence=it.get("confidence", None),
                canceled=canceled,
                canceled_overlap=canceled_overlap,
            ))

        cells, header_cell_indices = load_pp_cells(todo.pp_path)
        header_set = set(header_cell_indices)
        buckets = assign_lines_to_cells(cells, lines, pad=args.pad)

        merged_cells = []
        for i, cb in enumerate(cells):
            cell_lines = buckets.get(i, [])
            cell_text = build_cell_text(cell_lines, y_tol=args.y_tol)
            canceled_lines = [
                {"text": ln.text, "canceled_overlap": ln.canceled_overlap}
                for ln in cell_lines if ln.canceled
            ]
            merged_cells.append({
                "cell_index": i,
                "bbox": [cb[0], cb[1], cb[2], cb[3]],
                "text": cell_text,
                "line_count": len(cell_lines),
                "is_header": i in header_set,
                "cell_role": "header" if i in header_set else "body",
                "canceled": len(canceled_lines) > 0,
                "canceled_line_count": len(canceled_lines),
                "canceled_lines": canceled_lines,
            })

        canceled_line_count_total = sum(1 for ln in lines if ln.canceled)
        merged = {
            "table_image": str(img_path),
            "pp_cells_json": str(todo.pp_path),
            "header_cell_indices": header_cell_indices,
            "surya_results_dir": str(surya_out_dir / todo.rel.parent / todo.rel.stem),
            "cancel_mask_path": str(todo.cancel_mask_path),
            "cancel_mask_exists": cancel_mask_img is not None,
            "meta": {
                "task_name": "ocr_with_boxes",
                "torch_device": args.torch_device,
                "y_tol": args.y_tol,
                "pad": args.pad,
                "cancel_ratio_th": args.cancel_ratio_th,
                "surya_image_key": img_path.stem,
                "cell_count": len(cells),
                "header_cell_count": len(header_cell_indices),
                "line_count_total": len(lines),
                "canceled_line_count_total": canceled_line_count_total,
            },
            "cells": merged_cells,
        }

        todo.merged_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        index["items"].append({"table_image": str(img_path), "merged_json": str(todo.merged_path), "skipped": False})
        print(f"[OK] {todo.merged_path}")

    (out_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] {out_dir / 'index.json'}")


if __name__ == "__main__":
    main()
