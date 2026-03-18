#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

"""
이 스크립트는 등기부등본 PDF에서 표 영역을 추출한 뒤,
OpenCV 기반 선/교차점 분석으로 셀(cell) 박스를 생성하는 파이프라인입니다.

전체 흐름 요약
1) PDF -> 페이지 이미지 렌더링
2) LayoutDetection으로 페이지 내 table bbox 검출
3) table bbox 기준 crop 저장
4) OpenCV로 표 선(horizontal/vertical) 추출
5) 교차점(intersection) 기반 그래프를 만들고 4-cycle(사각 루프)로 셀 생성
6) PPStructure와 유사한 JSON 스키마(`table_xx__sub_00.json`)로 저장

디버깅 포인트
- debug/* 폴더에 중간 산출물(이진화/선마스크/교차점/연결엣지/최종셀)이 저장됨
- 말소선(빨간선) 제거 옵션, 선 연결(close), edge coverage 임계값으로 결과를 튜닝
"""

import argparse
from pathlib import Path
import json
from typing import List, Dict, Tuple, Optional

import fitz  # pymupdf
from PIL import Image
from tqdm import tqdm

import cv2
import numpy as np

from paddleocr import LayoutDetection

# 입력 PDF 경로
PDF_PATH = Path("/home/jeong/doongzi-ai/ocr-pipeline/data/서울특별시_은평구_불광동_105-41_제2층_제203호.pdf")
# 모든 결과(페이지/테이블 crop/셀 json/디버그 이미지) 저장 루트
OUT_DIR  = Path("/home/jeong/doongzi-ai/ocr-pipeline/opencv_cells/run_001")

# PDF 렌더 해상도(DPI). 높을수록 선 검출은 유리하지만 처리시간/메모리 증가
DPI = 200
# Paddle 레이아웃 모델명(페이지에서 table 후보 박스를 찾는 용도)
LAYOUT_MODEL_NAME = "PP-DocLayout-L"
# GPU 실행 (--layout-device 인자로 오버라이드 가능, e.g. "gpu:0", "gpu:1", "cpu")
LAYOUT_DEVICE = "gpu:0"
# GPU float16 추론 (cpu 실행 시에는 무시됨)
LAYOUT_PRECISION = "fp16"
# table label로 판정할 최소 confidence
LAYOUT_THRESHOLD = 0.5
# 레이아웃 박스 NMS 적용 여부
LAYOUT_NMS = True

# table crop 너무 크면 OOM 나니까 안전장치(긴 변 제한)
TABLE_LONG_SIDE = 2000  # OOM이면 1600, 글자 너무 작으면 2400

# -----------------------
# OpenCV 선 추출 파라미터 
# -----------------------
# morphology kernel 크기 비율(가로/세로 선 추출)
# 짧은 표선도 살리기 위해 커널을 더 작게 잡는다.
H_SCALE = 0.03
V_SCALE = 0.06

# connected-components 필터 기준: 짧은/약간 두꺼운 선도 통과시키도록 완화
MIN_H_LEN_RATIO = 0.03
MIN_V_LEN_RATIO = 0.05
MAX_THICKNESS = 14
MIN_ASPECT = 8.0

# 교차점 스냅(클러스터) 허용 오차.
# 값이 크면 서로 다른 축선이 합쳐지고, 작으면 같은 축선이 쪼개질 수 있다.
X_TOL = 10.0
Y_TOL = 10.0

# 최종 셀로 인정할 최소 폭/높이(노이즈 박스 제거)
MIN_CELL_W = 10
MIN_CELL_H = 10

# 중간 디버그 이미지 저장 여부
SAVE_DEBUG = True
# 디버그 저장 모드
# - full: 기존 디버그 산출물 전부 저장
# - mask-only: surya 말소판정에 필요한 00_red_mask.png만 저장
# - none: 디버그 산출물 저장 안 함
DEFAULT_DEBUG_MODE = "full" if SAVE_DEBUG else "none"

# 최종 셀 정렬 시, y1가 이 값(px) 이내면 같은 행으로 간주
SORT_Y_TOL = 2.0

# -----------------------
# NEW: 빨간 말소선 제거(옵션)
# -----------------------
# 등기부등본의 빨간 말소선이 표선으로 오검출되는 문제를 줄이기 위한 옵션
REMOVE_RED = True
# 빨간 영역 마스크를 확장(dilate)해 흔적을 더 넓게 제거
RED_DILATE_K = 5

# -----------------------
# NEW: "점-점 사이가 실제 선으로 이어졌는지" 판정
# -----------------------
# edge coverage 계산 시 선 두께 허용 band
EDGE_BAND = 3          # 선 두께/약간의 흔들림 허용 band
# 점-점 구간에 선 픽셀이 이 비율 이상 있으면 "연결된 edge"로 인정
EDGE_COV_TH = 0.05     # 매우 낮게: "있으면 이어라" (0.03~0.10 권장)
# 원본 좌표에서 ±search만큼 평행 이동하며 최적 coverage를 탐색
EDGE_SEARCH = 6        # y/x를 ±search로 스캔해서 coverage best 사용

# 끊긴 선을 살짝 이어주는 close (너무 크면 원치 않는 연결 발생)
CLOSE_K_H = 11         # 1로 두면 안 씀
CLOSE_K_V = 11

# 교차점 계산 시 허용할 좌표 오차(px)
# 0이면 기존처럼 정확히 같은 픽셀에서만 교차점 생성
INTERSECTION_TOL = 2

# -----------------------
# 보완: 병합(긴) 헤더 셀 검출
# -----------------------
# 기존 4-cycle 검출은 유지하고, 누락되는 "긴 행 병합셀"만 추가로 찾는다.
ENABLE_SPAN_ROW_CELLS = True
# span 후보는 최소 이 값 이상의 컬럼 폭을 가로질러야 함(2 = 최소 2칸 병합)
SPAN_MIN_COLSPAN = 2
# 기존 4-cycle 검출은 유지하고, 누락되는 "긴 열 병합셀(rowspan)"도 추가로 찾는다.
ENABLE_SPAN_COL_CELLS = True
# span 후보는 최소 이 값 이상의 행 높이를 세로로 가로질러야 함(2 = 최소 2칸 병합)
SPAN_MIN_ROWSPAN = 2
# span 후보 외곽 4변(상/하/좌/우) 선 존재 임계값
SPAN_EDGE_COV_TH = 0.08
# 후보 내부 세로 분할선 존재 임계값(이 값 이상이면 병합셀이 아님)
SPAN_SPLIT_COV_TH = 0.10
# row band에 base cell이 일부 있어도, 폭 커버 비율이 낮으면 span 보완을 시도한다.
# 너무 높으면(대부분 이미 base로 채워짐) 기존처럼 span 보완을 생략한다.
SPAN_ROW_BASE_CELL_INBAND_TH = 0.60
SPAN_ROW_SKIP_BASE_COVERAGE_TH = 0.90

# 교차점만으로 reps를 만들면 상단/중간 긴 헤더축이 빠질 수 있어,
# line mask 투영으로 축선을 보강한다.
AXIS_LINE_RATIO_H = 0.15
AXIS_LINE_RATIO_V = 0.15


# -----------------------
# 유틸 (PDF 렌더, crop)
# -----------------------
def _resize_long_side(img: Image.Image, long_side: int) -> Image.Image:
    """
    이미지의 긴 변을 `long_side`로 맞춰 축소한다.
    - 이미 긴 변이 `long_side` 이하이면 원본 유지
    - 비율을 유지한 채 bilinear로 리사이즈
    """
    w, h = img.size
    scale = long_side / max(w, h)
    if scale >= 1.0:
        return img
    nw, nh = int(w * scale), int(h * scale)
    return img.resize((nw, nh), Image.BILINEAR)


def crop_and_save(
    img_path: Path,
    bbox_xyxy,
    out_path: Path,
    long_side: int | None = None,
    pad: int = 0,
) -> None:
    """
    페이지 이미지에서 table bbox를 crop해서 저장한다.

    처리 순서
    1) bbox 좌표 정렬(혹시 x1>x2 / y1>y2 케이스 보정)
    2) pad를 적용하고 이미지 경계 밖으로 나가지 않게 clip
    3) 필요 시 긴 변 기준 리사이즈
    4) 경로 생성 후 PNG 저장
    """
    x1, y1, x2, y2 = bbox_xyxy
    img = Image.open(img_path).convert("RGB")
    W, H = img.size

    x1, x2 = sorted([int(x1), int(x2)])
    y1, y2 = sorted([int(y1), int(y2)])

    x1 = max(0, x1 - pad)
    y1 = max(0, y1 - pad)
    x2 = min(W, x2 + pad)
    y2 = min(H, y2 + pad)

    crop = img.crop((x1, y1, x2, y2))

    if long_side is not None:
        crop = _resize_long_side(crop, long_side)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    crop.save(out_path)


def render_pdf_iter(pdf_path: Path, out_dir: Path, dpi: int):
    """
    PDF를 페이지별 PNG로 렌더링하면서 `(page_index, 이미지경로)`를 yield한다.
    메모리를 아끼기 위해 전체를 리스트로 들고 있지 않고 스트리밍 형태로 처리한다.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(str(pdf_path))

    zoom = dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)

    for i, page in enumerate(doc):
        pix = page.get_pixmap(matrix=mat, alpha=False)
        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
        p = out_dir / f"page_{i:03d}.png"
        img.save(p)
        yield i, p


def detect_tables(page_img_path: str, model: LayoutDetection, threshold: float, nms: bool):
    """
    페이지 이미지에서 table 라벨 박스만 추출한다.
    LayoutDetection 결과 중 score 임계값 이상인 table만 반환.
    """
    out = model.predict(page_img_path, batch_size=1, layout_nms=nms)
    boxes = out[0].json["res"]["boxes"]
    tables = [
        b for b in boxes
        if b.get("label") == "table" and float(b.get("score", 0)) >= threshold
    ]
    return tables


# -----------------------
# table bbox 중복 제거 (outer만)
# -----------------------
BBox = Tuple[float, float, float, float]

def _norm_xyxy(b) -> BBox:
    """입력 bbox를 (x1<=x2, y1<=y2) 형태의 정규화된 xyxy로 변환."""
    x1, y1, x2, y2 = map(float, b)
    return (min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))

def _area(b: BBox) -> float:
    """bbox 면적."""
    x1, y1, x2, y2 = b
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)

def _intersection(a: BBox, b: BBox) -> float:
    """두 bbox의 교집합 면적."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    x1, y1 = max(ax1, bx1), max(ay1, by1)
    x2, y2 = min(ax2, bx2), min(ay2, by2)
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)

def _containment(inner: BBox, outer: BBox) -> float:
    """inner가 outer에 얼마나 포함되는지(0~1). 1이면 완전 포함."""
    a_in = _area(inner)
    if a_in <= 0:
        return 0.0
    return _intersection(inner, outer) / a_in

def keep_only_outer_tables(
    tables: List[Dict],
    contain_thr: float = 0.98,
) -> List[Dict]:
    """
    LayoutDetection이 중복 박스를 내놓는 경우를 정리한다.
    - 어떤 박스가 다른 박스에 거의 완전히 포함(containment>=contain_thr)되면
      더 작은(inner) 박스를 제거하고 outer만 유지한다.
    """
    if len(tables) <= 1:
        return tables

    bboxes = [_norm_xyxy(t["coordinate"]) for t in tables]
    keep = [True] * len(tables)

    for i in range(len(tables)):
        if not keep[i]:
            continue
        bi = bboxes[i]
        for j in range(len(tables)):
            if i == j or not keep[i]:
                continue
            bj = bboxes[j]
            if _containment(bi, bj) >= contain_thr and _area(bj) >= _area(bi):
                keep[i] = False

    return [t for t, k in zip(tables, keep) if k]


# -----------------------
# OpenCV: binarize/lines/intersections
# -----------------------
def adaptive_binarize(gray: np.ndarray) -> np.ndarray:
    """
    적응형 임계값으로 이진화.
    반환은 THRESH_BINARY_INV 형태이므로:
    - 선/글자(전경): 흰색(255)
    - 배경: 검은색(0)
    이후 morphology에서 "흰 픽셀"을 선 후보로 다룬다.
    """
    # 선/글자=흰색, 배경=검은색 (INV)
    bin_img = cv2.adaptiveThreshold(
        gray, 255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        31, 15
    )
    return bin_img

def build_line_mask(bin_inv: np.ndarray, orientation: str, scale: float = 0.06) -> np.ndarray:
    """
    erosion+dilation으로 특정 방향의 긴 선분을 강조한다.
    - orientation='h': 가로 커널(k,1)
    - orientation='v': 세로 커널(1,k)
    """
    H, W = bin_inv.shape[:2]
    if orientation == "h":
        k = max(10, int(W * scale))
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1))
    else:
        k = max(10, int(H * scale))
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, k))

    tmp = cv2.erode(bin_inv, kernel, iterations=1)
    line = cv2.dilate(tmp, kernel, iterations=1)
    return line

def filter_line_components(
    line_mask: np.ndarray,
    orientation: str,
    min_len_ratio: float = 0.08,
    max_thickness: int = 12,
    min_aspect: float = 15.0
) -> np.ndarray:
    """
    연결요소(CCL) 단위로 선 마스크를 필터링한다.
    목적:
    - 짧은 조각선/텍스트 잔재 제거
    - 너무 두꺼운 blob 제거
    - 가로/세로 선다운 종횡비(aspect)만 통과
    """
    H, W = line_mask.shape[:2]
    min_len = int((W if orientation == "h" else H) * min_len_ratio)

    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(line_mask, connectivity=8)

    keep = np.zeros_like(line_mask)
    for i in range(1, num_labels):
        x, y, w, h, area = stats[i]

        if orientation == "h":
            if w < min_len:
                continue
            if h > max_thickness:
                continue
            if (w / max(h, 1)) < min_aspect:
                continue
        else:
            if h < min_len:
                continue
            if w > max_thickness:
                continue
            if (h / max(w, 1)) < min_aspect:
                continue

        keep[labels == i] = 255

    return keep

def find_intersections(h_lines: np.ndarray, v_lines: np.ndarray):
    """
    가로선/세로선 교집합 마스크를 만들고,
    connected components 중심점을 교차점 후보로 반환한다.
    """
    # 1~2px 정도 어긋난 선도 교차점으로 잡기 위해
    # 교차점 계산 단계에서만 방향성 dilate를 적용한다.
    if INTERSECTION_TOL and INTERSECTION_TOL > 0:
        k = int(INTERSECTION_TOL) * 2 + 1
        h_for_inter = cv2.dilate(h_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (1, k)), iterations=1)
        v_for_inter = cv2.dilate(v_lines, cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1)), iterations=1)
    else:
        h_for_inter = h_lines
        v_for_inter = v_lines

    inter = cv2.bitwise_and(h_for_inter, v_for_inter)
    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(inter, connectivity=8)

    pts = []
    for i in range(1, num_labels):
        x, y = centroids[i]
        pts.append((float(x), float(y)))

    return inter, pts


# -----------------------
# 빨간 말소선 제거
# -----------------------
def mask_red_regions(bgr: np.ndarray) -> np.ndarray:
    """
    HSV에서 빨간색 영역 마스크 생성.
    빨강은 hue가 0 근처와 180 근처로 분리되어 있어 두 구간을 합친다.
    """
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)

    lower1 = np.array([0, 60, 60])
    upper1 = np.array([10, 255, 255])
    lower2 = np.array([170, 60, 60])
    upper2 = np.array([180, 255, 255])

    m1 = cv2.inRange(hsv, lower1, upper1)
    m2 = cv2.inRange(hsv, lower2, upper2)
    red = cv2.bitwise_or(m1, m2)

    if RED_DILATE_K and RED_DILATE_K > 1:
        k = int(RED_DILATE_K)
        red = cv2.dilate(red, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)), iterations=1)
    return red  # 0/255

def remove_red_from_binary(bin_inv: np.ndarray, red_mask: np.ndarray) -> np.ndarray:
    """이진화 결과에서 빨간 영역을 0으로 지워 선 검출에서 배제."""
    out = bin_inv.copy()
    out[red_mask > 0] = 0
    return out


# -----------------------
# 선 끊김 보강 + 선 존재 판정(coverage)
# -----------------------
def close_lines(mask: np.ndarray, axis: str, k: int) -> np.ndarray:
    """
    morphology close로 끊긴 선분을 이어준다.
    - k가 클수록 연결력은 강해지지만, 잘못 붙는 위험도 증가
    """
    if k is None or k <= 1:
        return mask
    if axis == "h":
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1))
    else:
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, k))
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

def edge_coverage(mask: np.ndarray,
                  x1: float, y1: float, x2: float, y2: float,
                  band: int,
                  axis: str) -> float:
    """
    특정 선분 구간 주변(band 포함)에서 흰 픽셀 비율을 계산.
    - axis='h': 수평 구간 coverage
    - axis='v': 수직 구간 coverage
    """
    h, w = mask.shape[:2]
    x1i, x2i = int(round(min(x1, x2))), int(round(max(x1, x2)))
    y1i, y2i = int(round(min(y1, y2))), int(round(max(y1, y2)))

    if axis == "h":
        y = y1i
        ya, yb = max(0, y - band), min(h, y + band + 1)
        xa, xb = max(0, x1i), min(w, x2i + 1)
        roi = mask[ya:yb, xa:xb]
    else:
        x = x1i
        xa, xb = max(0, x - band), min(w, x + band + 1)
        ya, yb = max(0, y1i), min(h, y2i + 1)
        roi = mask[ya:yb, xa:xb]

    denom = roi.size
    if denom <= 0:
        return 0.0
    return float((roi > 0).sum()) / float(denom)

def edge_coverage_best(mask: np.ndarray,
                       x1: float, y1: float, x2: float, y2: float,
                       band: int,
                       axis: str,
                       search: int) -> float:
    """
    좌표 오차를 감안하기 위해 평행 이동(±search)하며 최대 coverage를 사용.
    예) 수평선이면 y를 조금씩 위아래로 이동해 가장 잘 맞는 위치를 선택.
    """
    best = 0.0
    if axis == "h":
        for dy in range(-search, search + 1):
            best = max(best, edge_coverage(mask, x1, y1 + dy, x2, y2 + dy, band=band, axis="h"))
    else:
        for dx in range(-search, search + 1):
            best = max(best, edge_coverage(mask, x1 + dx, y1, x2 + dx, y2, band=band, axis="v"))
    return best


# -----------------------
# 축선 보강 (line mask projection)
# -----------------------
def axis_reps_from_line_mask(mask: np.ndarray, axis: str, ratio: float) -> List[float]:
    """
    선 마스크를 축으로 투영해서 x/y reps를 보강한다.
    - axis='y': 각 행의 흰 픽셀 비율을 보고 수평선 y축 후보 추출
    - axis='x': 각 열의 흰 픽셀 비율을 보고 수직선 x축 후보 추출
    """
    h, w = mask.shape[:2]
    if axis == "y":
        proj = (mask > 0).sum(axis=1).astype(np.float32) / max(1, w)
    else:
        proj = (mask > 0).sum(axis=0).astype(np.float32) / max(1, h)

    active = np.where(proj >= float(ratio))[0]
    if active.size == 0:
        return []

    reps: List[float] = []
    s = int(active[0])
    p = int(active[0])
    for idx in active[1:]:
        idx = int(idx)
        if idx == p + 1:
            p = idx
            continue
        reps.append((s + p) / 2.0)
        s = idx
        p = idx
    reps.append((s + p) / 2.0)
    return reps


# -----------------------
# 포인트 스냅(클러스터): 필터 제거(절대 sparse라고 날리지 않음)
# -----------------------
def cluster_1d(values: List[float], tol: float) -> List[float]:
    if not values:
        return []
    values = sorted(values)
    clusters = [[values[0]]]
    for v in values[1:]:
        if abs(v - clusters[-1][-1]) <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    reps = [float(np.mean(c)) for c in clusters]
    return reps

def merge_reps(primary: List[float], extra: List[float], tol: float) -> List[float]:
    """
    두 reps 집합을 tolerance 기반으로 합쳐 하나의 정렬 reps로 만든다.
    """
    if not primary and not extra:
        return []
    return cluster_1d(list(primary) + list(extra), tol=tol)

def snap_to_reps(v: float, reps: List[float]) -> int:
    # reps가 정렬되어 있다고 가정
    # 가장 가까운 rep index
    if not reps:
        return -1
    # 이진탐색으로 근접 찾기
    lo, hi = 0, len(reps) - 1
    while lo <= hi:
        mid = (lo + hi) // 2
        if reps[mid] < v:
            lo = mid + 1
        else:
            hi = mid - 1
    cand = []
    if 0 <= lo < len(reps):
        cand.append(lo)
    if 0 <= lo - 1 < len(reps):
        cand.append(lo - 1)
    best_i = cand[0]
    best_d = abs(reps[best_i] - v)
    for i in cand[1:]:
        d = abs(reps[i] - v)
        if d < best_d:
            best_d = d
            best_i = i
    return best_i


# -----------------------
# 셀 생성: "실제 교차점 + 실제 선" 기반 neighbor graph
# -----------------------
Node = Tuple[int, int]  # (ri, ci)

def build_neighbors_from_points_and_lines(
    pts: List[Tuple[float, float]],
    x_reps: List[float],
    y_reps: List[float],
    h_lines: np.ndarray,
    v_lines: np.ndarray,
    cov_th: float,
    band: int,
    search: int,
) -> Tuple[Dict[Node, Node], Dict[Node, Node], Dict[Node, Tuple[float,float]]]:
    """
    right_neighbor[(r,c)] = (r, c2)  (같은 행에서 '다음 교차점'으로)
    down_neighbor[(r,c)]  = (r2, c)  (같은 열에서 '다음 교차점'으로)
    node_xy[(r,c)] = (x_rep[c], y_rep[r])
    """
    # 1) 포인트들을 (ri,ci)로 스냅하고, 그 좌표에 실제 교차점 존재 표시
    present: Dict[Node, bool] = {}
    for (x, y) in pts:
        ri = snap_to_reps(y, y_reps)
        ci = snap_to_reps(x, x_reps)
        if ri < 0 or ci < 0:
            continue
        present[(ri, ci)] = True

    node_xy: Dict[Node, Tuple[float, float]] = {
        (ri, ci): (x_reps[ci], y_reps[ri]) for (ri, ci) in present.keys()
    }

    # close로 약간 보강(필요 없으면 k=1로)
    h2 = close_lines(h_lines, "h", k=CLOSE_K_H)
    v2 = close_lines(v_lines, "v", k=CLOSE_K_V)

    # 2) 행별로 실제 교차점만 정렬해서 "연속 점"끼리 연결
    right_neighbor: Dict[Node, Node] = {}
    rows: Dict[int, List[int]] = {}
    for (ri, ci) in present.keys():
        rows.setdefault(ri, []).append(ci)

    for ri, cis in rows.items():
        cis = sorted(set(cis), key=lambda c: x_reps[c])
        if len(cis) < 2:
            continue
        y = y_reps[ri]
        for a, b in zip(cis[:-1], cis[1:]):
            x1, x2 = x_reps[a], x_reps[b]
            cov = edge_coverage_best(h2, x1, y, x2, y, band=band, axis="h", search=search)
            if cov >= cov_th:
                right_neighbor[(ri, a)] = (ri, b)

    # 3) 열별로 실제 교차점만 정렬해서 "연속 점"끼리 연결
    down_neighbor: Dict[Node, Node] = {}
    cols: Dict[int, List[int]] = {}
    for (ri, ci) in present.keys():
        cols.setdefault(ci, []).append(ri)

    for ci, ris in cols.items():
        ris = sorted(set(ris), key=lambda r: y_reps[r])
        if len(ris) < 2:
            continue
        x = x_reps[ci]
        for a, b in zip(ris[:-1], ris[1:]):
            y1, y2 = y_reps[a], y_reps[b]
            cov = edge_coverage_best(v2, x, y1, x, y2, band=band, axis="v", search=search)
            if cov >= cov_th:
                down_neighbor[(a, ci)] = (b, ci)

    return right_neighbor, down_neighbor, node_xy

def cells_from_neighbors(
    right_neighbor: Dict[Node, Node],
    down_neighbor: Dict[Node, Node],
    node_xy: Dict[Node, Tuple[float, float]],
    min_w: int,
    min_h: int,
) -> List[Tuple[float, float, float, float]]:
    """
    4-cycle 찾기:
    TL -> R
    TL -> D
    R  -> RD (down)
    D  -> DR (right)
    그리고 RD==DR이면 셀
    """
    boxes = []
    nodes = list(node_xy.keys())

    for tl in nodes:
        if tl not in right_neighbor:
            continue
        if tl not in down_neighbor:
            continue

        r = right_neighbor[tl]
        d = down_neighbor[tl]

        if r not in down_neighbor:
            continue
        if d not in right_neighbor:
            continue

        rd = down_neighbor[r]
        dr = right_neighbor[d]

        if rd != dr:
            continue

        # 좌표
        x_tl, y_tl = node_xy[tl]
        x_r,  y_r  = node_xy[r]
        x_d,  y_d  = node_xy[d]
        x_br, y_br = node_xy[rd]

        x1 = float(min(x_tl, x_br))
        y1 = float(min(y_tl, y_br))
        x2 = float(max(x_tl, x_br))
        y2 = float(max(y_tl, y_br))

        if (x2 - x1) < min_w or (y2 - y1) < min_h:
            continue

        boxes.append((x1, y1, x2, y2))

    # 중복 제거(동일/거의 동일)
    boxes = sorted(boxes, key=lambda b: (b[1], b[0], b[3], b[2]))
    dedup = []
    for b in boxes:
        if not dedup:
            dedup.append(b)
            continue
        x1,y1,x2,y2 = b
        px1,py1,px2,py2 = dedup[-1]
        if abs(x1-px1) <= 1.0 and abs(y1-py1) <= 1.0 and abs(x2-px2) <= 1.0 and abs(y2-py2) <= 1.0:
            continue
        dedup.append(b)

    return dedup


def dedup_boxes(boxes: List[Tuple[float, float, float, float]], eps: float = 1.0) -> List[Tuple[float, float, float, float]]:
    """좌표가 거의 같은 박스를 중복 제거한다."""
    if not boxes:
        return []
    boxes = sorted(boxes, key=lambda b: (b[1], b[0], b[3], b[2]))
    out: List[Tuple[float, float, float, float]] = []
    for b in boxes:
        if not out:
            out.append(b)
            continue
        x1, y1, x2, y2 = b
        px1, py1, px2, py2 = out[-1]
        if abs(x1 - px1) <= eps and abs(y1 - py1) <= eps and abs(x2 - px2) <= eps and abs(y2 - py2) <= eps:
            continue
        out.append(b)
    return out


def sort_boxes_row_major_with_tolerance(
    boxes: List[Tuple[float, float, float, float]],
    y_tol: float = 2.0,
) -> List[Tuple[float, float, float, float]]:
    """
    row-major 정렬(위->아래, 좌->우) with y tolerance.
    y1 차이가 y_tol 이내면 같은 행으로 묶고, 행 내부는 x1 기준으로 정렬한다.
    """
    if not boxes:
        return []

    items = sorted(boxes, key=lambda b: (b[1], b[0], b[3], b[2]))
    rows: List[List[Tuple[float, float, float, float]]] = []

    cur_row = [items[0]]
    cur_ref = float(items[0][1])  # 현재 행의 대표 y1(평균)

    for b in items[1:]:
        y = float(b[1])
        if abs(y - cur_ref) <= y_tol:
            cur_row.append(b)
            cur_ref = (cur_ref * (len(cur_row) - 1) + y) / len(cur_row)
        else:
            rows.append(cur_row)
            cur_row = [b]
            cur_ref = y
    rows.append(cur_row)

    out: List[Tuple[float, float, float, float]] = []
    for row in rows:
        row.sort(key=lambda b: (b[0], b[1], b[3], b[2]))
        out.extend(row)
    return out


def detect_spanning_row_cells(
    x_reps: List[float],
    y_reps: List[float],
    h_lines: np.ndarray,
    v_lines: np.ndarray,
    min_w: int,
    min_h: int,
    edge_cov_th: float,
    split_cov_th: float,
    band: int,
    search: int,
    min_colspan: int,
    base_cells: List[Tuple[float, float, float, float]],
) -> List[Tuple[float, float, float, float]]:
    """
    4-cycle에서 빠지는 "긴 행 병합셀"을 추가 검출한다.

    보수적 동작:
    - 기존 base_cells가 있는 행 band는 건드리지 않는다(기존 성능 보호).
    - 내부 세로 분할선이 있으면 span 후보를 버린다.
    """
    if len(x_reps) < 2 or len(y_reps) < 2:
        return []

    h2 = close_lines(h_lines, "h", k=CLOSE_K_H)
    v2 = close_lines(v_lines, "v", k=CLOSE_K_V)
    spans: List[Tuple[float, float, float, float]] = []

    for ri in range(len(y_reps) - 1):
        y1 = float(y_reps[ri])
        y2 = float(y_reps[ri + 1])
        if (y2 - y1) < min_h:
            continue

        # 이 행 구간의 base 셀 폭 커버 비율이 매우 높으면 span 보완을 생략한다.
        # (기존 성능 보호) 단, 일부만 채워진 행은 누락 셀 보완을 위해 진행한다.
        row_band = (float(x_reps[0]), y1, float(x_reps[-1]), y2)
        row_x1, row_x2 = float(x_reps[0]), float(x_reps[-1])
        row_w = max(1e-6, row_x2 - row_x1)
        covered_x: List[Tuple[float, float]] = []
        for b in base_cells:
            inter = _intersection(b, row_band)
            if inter <= 0:
                continue
            if inter / max(_area(b), 1e-6) < SPAN_ROW_BASE_CELL_INBAND_TH:
                continue
            bx1, _, bx2, _ = b
            xa = max(row_x1, float(bx1))
            xb = min(row_x2, float(bx2))
            if (xb - xa) > 0:
                covered_x.append((xa, xb))

        if covered_x:
            covered_x.sort(key=lambda t: (t[0], t[1]))
            merged: List[Tuple[float, float]] = [covered_x[0]]
            for xa, xb in covered_x[1:]:
                pa, pb = merged[-1]
                if xa <= pb:
                    merged[-1] = (pa, max(pb, xb))
                else:
                    merged.append((xa, xb))
            covered_w = sum(max(0.0, xb - xa) for xa, xb in merged)
            covered_ratio = covered_w / row_w
            if covered_ratio >= SPAN_ROW_SKIP_BASE_COVERAGE_TH:
                continue

        # 행 band 안에서 병합 구간 탐색
        for ci1 in range(len(x_reps) - 1):
            for ci2 in range(ci1 + min_colspan, len(x_reps)):
                x1 = float(x_reps[ci1])
                x2 = float(x_reps[ci2])
                if (x2 - x1) < min_w:
                    continue

                # 외곽 4변 존재 확인
                top_cov = edge_coverage_best(h2, x1, y1, x2, y1, band=band, axis="h", search=search)
                if top_cov < edge_cov_th:
                    continue
                bot_cov = edge_coverage_best(h2, x1, y2, x2, y2, band=band, axis="h", search=search)
                if bot_cov < edge_cov_th:
                    continue
                left_cov = edge_coverage_best(v2, x1, y1, x1, y2, band=band, axis="v", search=search)
                if left_cov < edge_cov_th:
                    continue
                right_cov = edge_coverage_best(v2, x2, y1, x2, y2, band=band, axis="v", search=search)
                if right_cov < edge_cov_th:
                    continue

                # 내부 세로 분할선이 있으면 병합셀이 아님
                has_inner_split = False
                for ci_mid in range(ci1 + 1, ci2):
                    xm = float(x_reps[ci_mid])
                    cov_mid = edge_coverage_best(v2, xm, y1, xm, y2, band=band, axis="v", search=search)
                    if cov_mid >= split_cov_th:
                        has_inner_split = True
                        break
                if has_inner_split:
                    continue

                cand = (x1, y1, x2, y2)

                # 기존 셀과 많이 겹치는 후보는 버린다.
                overlap_base = False
                for b in base_cells:
                    inter = _intersection(cand, b)
                    if inter <= 0:
                        continue
                    if inter / max(_area(b), 1e-6) >= 0.5:
                        overlap_base = True
                        break
                if overlap_base:
                    continue

                spans.append(cand)

    # 큰 span을 우선 보존하고 내부 포함된 작은 후보는 제거
    spans = sorted(dedup_boxes(spans, eps=1.0), key=_area, reverse=True)
    keep: List[Tuple[float, float, float, float]] = []
    for s in spans:
        if any(_containment(s, k) >= 0.98 for k in keep):
            continue
        keep.append(s)
    keep = sort_boxes_row_major_with_tolerance(keep, y_tol=SORT_Y_TOL)
    return keep


def detect_spanning_col_cells(
    x_reps: List[float],
    y_reps: List[float],
    h_lines: np.ndarray,
    v_lines: np.ndarray,
    min_w: int,
    min_h: int,
    edge_cov_th: float,
    split_cov_th: float,
    band: int,
    search: int,
    min_rowspan: int,
    base_cells: List[Tuple[float, float, float, float]],
) -> List[Tuple[float, float, float, float]]:
    """
    4-cycle에서 빠지는 "긴 열 병합셀(rowspan)"을 추가 검출한다.
    """
    if len(x_reps) < 2 or len(y_reps) < 2:
        return []

    h2 = close_lines(h_lines, "h", k=CLOSE_K_H)
    v2 = close_lines(v_lines, "v", k=CLOSE_K_V)
    spans: List[Tuple[float, float, float, float]] = []

    # rowspan은 기본적으로 "단일 컬럼 폭(x_i~x_{i+1})"에서만 탐색
    for ci in range(len(x_reps) - 1):
        x1 = float(x_reps[ci])
        x2 = float(x_reps[ci + 1])
        if (x2 - x1) < min_w:
            continue

        for ri1 in range(len(y_reps) - 1):
            for ri2 in range(ri1 + min_rowspan, len(y_reps)):
                y1 = float(y_reps[ri1])
                y2 = float(y_reps[ri2])
                if (y2 - y1) < min_h:
                    continue

                # 외곽 4변 존재 확인
                top_cov = edge_coverage_best(h2, x1, y1, x2, y1, band=band, axis="h", search=search)
                if top_cov < edge_cov_th:
                    continue
                bot_cov = edge_coverage_best(h2, x1, y2, x2, y2, band=band, axis="h", search=search)
                if bot_cov < edge_cov_th:
                    continue
                left_cov = edge_coverage_best(v2, x1, y1, x1, y2, band=band, axis="v", search=search)
                if left_cov < edge_cov_th:
                    continue
                right_cov = edge_coverage_best(v2, x2, y1, x2, y2, band=band, axis="v", search=search)
                if right_cov < edge_cov_th:
                    continue

                # 내부 가로 분할선이 있으면 rowspan이 아님
                has_inner_split = False
                for ri_mid in range(ri1 + 1, ri2):
                    ym = float(y_reps[ri_mid])
                    cov_mid = edge_coverage_best(h2, x1, ym, x2, ym, band=band, axis="h", search=search)
                    if cov_mid >= split_cov_th:
                        has_inner_split = True
                        break
                if has_inner_split:
                    continue

                cand = (x1, y1, x2, y2)

                # 기존 셀과 이미 충분히 겹치면 추가하지 않음
                overlap_base = False
                for b in base_cells:
                    inter = _intersection(cand, b)
                    if inter <= 0:
                        continue
                    if inter / max(_area(b), 1e-6) >= 0.5:
                        overlap_base = True
                        break
                if overlap_base:
                    continue

                spans.append(cand)

    spans = sorted(dedup_boxes(spans, eps=1.0), key=_area, reverse=True)
    keep: List[Tuple[float, float, float, float]] = []
    for s in spans:
        if any(_containment(s, k) >= 0.98 for k in keep):
            continue
        keep.append(s)
    keep = sort_boxes_row_major_with_tolerance(keep, y_tol=SORT_Y_TOL)
    return keep


def header_indices_from_span_cells(
    cells: List[Tuple[float, float, float, float]],
    span_cells: List[Tuple[float, float, float, float]],
    contain_thr: float = 0.98,
    iou_thr: float = 0.80,
) -> List[int]:
    """
    최종 cells 중에서 span_cells와 사실상 동일한 셀의 index를 헤더 index로 표기한다.
    """
    if not cells or not span_cells:
        return []

    header_idx: List[int] = []
    for i, c in enumerate(cells):
        for s in span_cells:
            inter = _intersection(c, s)
            if inter <= 0:
                continue
            union = _area(c) + _area(s) - inter
            iou = (inter / union) if union > 0 else 0.0
            if (
                iou >= iou_thr
                or _containment(c, s) >= contain_thr
                or _containment(s, c) >= contain_thr
            ):
                header_idx.append(i)
                break
    return header_idx


# -----------------------
# 디버그 draw
# -----------------------
def draw_debug_overlay(img_bgr, h_lines, v_lines, inter, pts):
    overlay = img_bgr.copy()

    h_col = cv2.cvtColor(h_lines, cv2.COLOR_GRAY2BGR)
    v_col = cv2.cvtColor(v_lines, cv2.COLOR_GRAY2BGR)

    # h: blue, v: red
    h_col[:, :, 1:] = 0
    v_col[:, :, [0, 1]] = 0

    overlay = cv2.addWeighted(overlay, 1.0, h_col, 0.7, 0)
    overlay = cv2.addWeighted(overlay, 1.0, v_col, 0.7, 0)

    for (x, y) in pts:
        cv2.circle(overlay, (int(round(x)), int(round(y))), 3, (0, 255, 255), -1)

    return overlay

def draw_boxes(img_bgr: np.ndarray, boxes: List[Tuple[float,float,float,float]], color=(0,255,0), thickness=2) -> np.ndarray:
    out = img_bgr.copy()
    for x1, y1, x2, y2 in boxes:
        cv2.rectangle(out, (int(round(x1)), int(round(y1))), (int(round(x2)), int(round(y2))), color, thickness)
    return out

def draw_edges(img_bgr: np.ndarray,
               right_neighbor: Dict[Node, Node],
               down_neighbor: Dict[Node, Node],
               node_xy: Dict[Node, Tuple[float,float]]) -> np.ndarray:
    out = img_bgr.copy()
    # right edges: cyan
    for a, b in right_neighbor.items():
        xa, ya = node_xy[a]
        xb, yb = node_xy[b]
        cv2.line(out, (int(round(xa)), int(round(ya))), (int(round(xb)), int(round(yb))), (255, 255, 0), 2)
    # down edges: magenta
    for a, b in down_neighbor.items():
        xa, ya = node_xy[a]
        xb, yb = node_xy[b]
        cv2.line(out, (int(round(xa)), int(round(ya))), (int(round(xb)), int(round(yb))), (255, 0, 255), 2)
    return out


# -----------------------
# 핵심: 셀 박스 추출 (overlay 기준)
# -----------------------
def extract_cell_boxes_opencv(
    table_img_path: Path,
    debug_dir: Optional[Path] = None,
    debug_mode: str = "full",
) -> Tuple[List[List[float]], List[int]]:
    debug_mode = (debug_mode or "full").lower()
    img = cv2.imread(str(table_img_path), cv2.IMREAD_COLOR)
    if img is None:
        raise FileNotFoundError(f"Cannot read image: {table_img_path}")

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bin_img = adaptive_binarize(gray)

    red_mask = None
    if REMOVE_RED:
        red_mask = mask_red_regions(img)
        bin_img = remove_red_from_binary(bin_img, red_mask)

    # 1) 선 후보 추출
    h_lines = build_line_mask(bin_img, "h", scale=H_SCALE)
    v_lines = build_line_mask(bin_img, "v", scale=V_SCALE)

    # 2) connected components로 "선스러운 것"만 남기기
    h_lines = filter_line_components(
        h_lines, "h",
        min_len_ratio=MIN_H_LEN_RATIO,
        max_thickness=MAX_THICKNESS,
        min_aspect=MIN_ASPECT
    )
    v_lines = filter_line_components(
        v_lines, "v",
        min_len_ratio=MIN_V_LEN_RATIO,
        max_thickness=MAX_THICKNESS,
        min_aspect=MIN_ASPECT
    )

    # 3) 교차점
    inter, pts = find_intersections(h_lines, v_lines)
    if len(pts) < 4:
        if debug_dir is not None and debug_mode != "none":
            debug_dir.mkdir(parents=True, exist_ok=True)
            if red_mask is not None:
                cv2.imwrite(str(debug_dir / "00_red_mask.png"), red_mask)
            if debug_mode == "full":
                cv2.imwrite(str(debug_dir / "01_gray.png"), gray)
                cv2.imwrite(str(debug_dir / "02_bin_clean.png"), bin_img)
                cv2.imwrite(str(debug_dir / "03_h_lines.png"), h_lines)
                cv2.imwrite(str(debug_dir / "04_v_lines.png"), v_lines)
                cv2.imwrite(str(debug_dir / "05_intersections.png"), inter)
                overlay = draw_debug_overlay(img, h_lines, v_lines, inter, pts)
                cv2.imwrite(str(debug_dir / "06_overlay_lines_points.png"), overlay)
                report = {"intersections": len(pts), "cells": 0, "reason": "too_few_points"}
                (debug_dir / "report.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
        return [], []

    # 4) 포인트로부터 reps 생성
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    x_reps = cluster_1d(xs, tol=X_TOL)
    y_reps = cluster_1d(ys, tol=Y_TOL)

    # 4-1) line mask projection 기반 축선 보강
    # (교차점이 없는 긴 헤더행/구분행의 y축선, 일부 x축선을 보완)
    x_line_reps = axis_reps_from_line_mask(v_lines, axis="x", ratio=AXIS_LINE_RATIO_V)
    y_line_reps = axis_reps_from_line_mask(h_lines, axis="y", ratio=AXIS_LINE_RATIO_H)
    x_reps = merge_reps(x_reps, x_line_reps, tol=X_TOL)
    y_reps = merge_reps(y_reps, y_line_reps, tol=Y_TOL)

    # 5) neighbor graph 구성(연속 교차점만 연결)
    right_neighbor, down_neighbor, node_xy = build_neighbors_from_points_and_lines(
        pts=pts,
        x_reps=x_reps,
        y_reps=y_reps,
        h_lines=h_lines,
        v_lines=v_lines,
        cov_th=EDGE_COV_TH,
        band=EDGE_BAND,
        search=EDGE_SEARCH,
    )

    # 6) 4-cycle로 기본 셀 생성
    base_cells = cells_from_neighbors(
        right_neighbor=right_neighbor,
        down_neighbor=down_neighbor,
        node_xy=node_xy,
        min_w=MIN_CELL_W,
        min_h=MIN_CELL_H,
    )

    # 7) 누락되는 병합셀(row/col span) 보완(기존 셀을 건드리지 않고 추가)
    span_row_cells: List[Tuple[float, float, float, float]] = []
    if ENABLE_SPAN_ROW_CELLS:
        span_row_cells = detect_spanning_row_cells(
            x_reps=x_reps,
            y_reps=y_reps,
            h_lines=h_lines,
            v_lines=v_lines,
            min_w=MIN_CELL_W,
            min_h=MIN_CELL_H,
            edge_cov_th=SPAN_EDGE_COV_TH,
            split_cov_th=SPAN_SPLIT_COV_TH,
            band=EDGE_BAND,
            search=EDGE_SEARCH,
            min_colspan=SPAN_MIN_COLSPAN,
            base_cells=base_cells,
        )
    span_col_cells: List[Tuple[float, float, float, float]] = []
    if ENABLE_SPAN_COL_CELLS:
        span_col_cells = detect_spanning_col_cells(
            x_reps=x_reps,
            y_reps=y_reps,
            h_lines=h_lines,
            v_lines=v_lines,
            min_w=MIN_CELL_W,
            min_h=MIN_CELL_H,
            edge_cov_th=SPAN_EDGE_COV_TH,
            split_cov_th=SPAN_SPLIT_COV_TH,
            band=EDGE_BAND,
            search=EDGE_SEARCH,
            min_rowspan=SPAN_MIN_ROWSPAN,
            base_cells=base_cells,
        )
    span_cells = dedup_boxes(span_row_cells + span_col_cells, eps=1.0)

    cells = dedup_boxes(base_cells + span_cells, eps=1.0)
    cells = sort_boxes_row_major_with_tolerance(cells, y_tol=SORT_Y_TOL)
    # header는 rowspan(세로 병합)로 생긴 셀은 제외하고, row-span(가로 병합) 기반만 반영
    header_cell_indices = header_indices_from_span_cells(cells, dedup_boxes(span_row_cells, eps=1.0))

    # 디버그
    if debug_dir is not None and debug_mode != "none":
        debug_dir.mkdir(parents=True, exist_ok=True)
        if red_mask is not None:
            cv2.imwrite(str(debug_dir / "00_red_mask.png"), red_mask)
        if debug_mode == "full":
            cv2.imwrite(str(debug_dir / "01_gray.png"), gray)
            cv2.imwrite(str(debug_dir / "02_bin_clean.png"), bin_img)
            cv2.imwrite(str(debug_dir / "03_h_lines.png"), h_lines)
            cv2.imwrite(str(debug_dir / "04_v_lines.png"), v_lines)
            cv2.imwrite(str(debug_dir / "05_intersections.png"), inter)

            overlay = draw_debug_overlay(img, h_lines, v_lines, inter, pts)
            cv2.imwrite(str(debug_dir / "06_overlay_lines_points.png"), overlay)

            # 실제 연결된 edge만 그려보기(원인 분석용)
            edge_vis = draw_edges(img, right_neighbor, down_neighbor, node_xy)
            cv2.imwrite(str(debug_dir / "07_edges_right_down.png"), edge_vis)

            cell_vis = draw_boxes(img, cells, color=(0, 255, 0), thickness=2)
            cv2.imwrite(str(debug_dir / "08_cells.png"), cell_vis)

            if span_cells:
                span_vis = draw_boxes(img, span_cells, color=(0, 165, 255), thickness=2)
                cv2.imwrite(str(debug_dir / "09_span_cells.png"), span_vis)

            report = {
                "intersections": len(pts),
                "x_reps": len(x_reps),
                "y_reps": len(y_reps),
                "right_edges": len(right_neighbor),
                "down_edges": len(down_neighbor),
                "base_cells": len(base_cells),
                "span_row_cells": len(span_row_cells),
                "span_col_cells": len(span_col_cells),
                "span_cells": len(span_cells),
                "header_cells": len(header_cell_indices),
                "cells": len(cells),
                "EDGE_COV_TH": EDGE_COV_TH,
                "EDGE_BAND": EDGE_BAND,
                "EDGE_SEARCH": EDGE_SEARCH,
                "INTERSECTION_TOL": INTERSECTION_TOL,
                "CLOSE_K_H": CLOSE_K_H,
                "CLOSE_K_V": CLOSE_K_V,
                "AXIS_LINE_RATIO_H": AXIS_LINE_RATIO_H,
                "AXIS_LINE_RATIO_V": AXIS_LINE_RATIO_V,
                "ENABLE_SPAN_ROW_CELLS": ENABLE_SPAN_ROW_CELLS,
                "ENABLE_SPAN_COL_CELLS": ENABLE_SPAN_COL_CELLS,
                "SPAN_MIN_COLSPAN": SPAN_MIN_COLSPAN,
                "SPAN_MIN_ROWSPAN": SPAN_MIN_ROWSPAN,
                "SPAN_EDGE_COV_TH": SPAN_EDGE_COV_TH,
                "SPAN_SPLIT_COV_TH": SPAN_SPLIT_COV_TH,
                "SPAN_ROW_BASE_CELL_INBAND_TH": SPAN_ROW_BASE_CELL_INBAND_TH,
                "SPAN_ROW_SKIP_BASE_COVERAGE_TH": SPAN_ROW_SKIP_BASE_COVERAGE_TH,
            }
            (debug_dir / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    cell_box_list = [[float(x1), float(y1), float(x2), float(y2)] for (x1, y1, x2, y2) in cells]
    return cell_box_list, header_cell_indices


# -----------------------
# table 1장 -> JSON 저장 (PPStructure 스키마)
# -----------------------
def run_opencv_on_table_image(
    table_img_path: Path,
    output_dir: Path,
    debug_dir: Optional[Path] = None,
    debug_mode: str = "full",
) -> List[Dict]:
    output_dir.mkdir(parents=True, exist_ok=True)

    cell_box_list, header_cell_indices = extract_cell_boxes_opencv(
        table_img_path,
        debug_dir=debug_dir,
        debug_mode=debug_mode,
    )

    sub_table = {
        "input_path": str(table_img_path),
        "cell_count": len(cell_box_list),
        "cell_box_list": cell_box_list,
        "header_cell_indices": header_cell_indices,
    }

    # 이전 파일 정리
    for p in output_dir.glob(f"{table_img_path.stem}__sub_*.json"):
        p.unlink(missing_ok=True)

    out_path = output_dir / f"{table_img_path.stem}__sub_00.json"
    out_path.write_text(json.dumps(sub_table, ensure_ascii=False, indent=2), encoding="utf-8")

    return [{
        "json_path": str(out_path),
        "cell_count": len(cell_box_list),
    }]


# -----------------------
# main
# -----------------------
def main():
    ap = argparse.ArgumentParser(description="PDF -> table crops -> OpenCV cell boxes")
    ap.add_argument("--pdf-path", type=str, default=str(PDF_PATH), help="입력 PDF 경로")
    ap.add_argument("--out-dir", type=str, default=str(OUT_DIR), help="중간/결과 산출물 루트")
    ap.add_argument("--dpi", type=int, default=DPI, help="PDF 렌더 DPI")
    ap.add_argument(
        "--debug-mode",
        type=str,
        choices=["full", "mask-only", "none"],
        default=DEFAULT_DEBUG_MODE,
        help="디버그 저장 모드",
    )
    ap.add_argument("--layout-threshold", type=float, default=LAYOUT_THRESHOLD, help="레이아웃 score 임계값")
    ap.add_argument("--table-long-side", type=int, default=TABLE_LONG_SIDE, help="table crop 긴 변 제한")
    ap.add_argument("--layout-device", type=str, default=LAYOUT_DEVICE, help="Paddle 레이아웃 모델 디바이스 (기본: gpu:0)")
    ap.add_argument("--layout-nms", dest="layout_nms", action="store_true", help="레이아웃 NMS 사용")
    ap.add_argument("--no-layout-nms", dest="layout_nms", action="store_false", help="레이아웃 NMS 미사용")
    ap.set_defaults(layout_nms=LAYOUT_NMS)
    args = ap.parse_args()

    pdf_path = Path(args.pdf_path)
    out_dir = Path(args.out_dir)
    dpi = int(args.dpi)
    debug_mode = args.debug_mode
    layout_device = args.layout_device

    pages_dir = out_dir / "pages"
    tables_dir = out_dir / "tables"
    cells_dir = out_dir / "opencv_cells"
    debug_root = out_dir / "debug"

    out_dir.mkdir(parents=True, exist_ok=True)

    # GPU: fp16 추론 적용 / CPU: mkldnn 비활성화(oneDNN PIR 오류 회피)
    layout_kwargs: dict = {"model_name": LAYOUT_MODEL_NAME, "device": layout_device}
    if layout_device.lower().startswith("cpu"):
        layout_kwargs["enable_mkldnn"] = False
    else:
        layout_kwargs["precision"] = LAYOUT_PRECISION
    layout_model = LayoutDetection(**layout_kwargs)
    final = {"input": str(pdf_path), "dpi": dpi, "pages": []}

    for p_idx, page_img in tqdm(render_pdf_iter(pdf_path, pages_dir, dpi), desc="pages"):
        tables = detect_tables(
            str(page_img),
            model=layout_model,
            threshold=float(args.layout_threshold),
            nms=bool(args.layout_nms),
        )
        tables = keep_only_outer_tables(tables, contain_thr=0.98)

        page_out = {"page_index": p_idx, "page_image": str(page_img), "tables": []}

        for t_idx, tb in enumerate(tables):
            bbox = tb["coordinate"]
            score = float(tb.get("score", 0))

            table_img_path = tables_dir / f"page_{p_idx:03d}" / f"table_{t_idx:02d}.png"
            crop_and_save(page_img, bbox, table_img_path, long_side=int(args.table_long_side), pad=15)

            debug_dir = None
            if debug_mode != "none":
                debug_dir = debug_root / f"page_{p_idx:03d}" / f"table_{t_idx:02d}"

            sub_tables = run_opencv_on_table_image(
                table_img_path=table_img_path,
                output_dir=cells_dir / f"page_{p_idx:03d}",
                debug_dir=debug_dir,
                debug_mode=debug_mode,
            )

            page_out["tables"].append({
                "table_index": t_idx,
                "score": score,
                "bbox": bbox,
                "table_image": str(table_img_path),
                "sub_tables": sub_tables,
            })

        final["pages"].append(page_out)

    (out_dir / "final.json").write_text(json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[OK] saved:", out_dir / "final.json")


if __name__ == "__main__":
    main()
