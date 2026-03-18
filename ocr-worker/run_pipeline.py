#!/usr/bin/env python3
from __future__ import annotations

import argparse
import importlib.util
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
PPSTRUCTURE_RUNNER = PROJECT_ROOT / "ppstructurev3" / "runner_opencv.py"
SURYA_RUNNER = PROJECT_ROOT / "surya" / "runner.py"
JSON_RUNNER = PROJECT_ROOT / "json_structure" / "runner.py"


def run_cmd(cmd: list[str], cwd: Path) -> None:
    """subprocess로 외부 스크립트를 실행한다. 무거운 의존성 격리가 필요한 단계에 사용."""
    print("[RUN]", " ".join(shlex.quote(x) for x in cmd), flush=True)
    subprocess.run(cmd, cwd=str(cwd), check=True)


def run_module(script_path: Path, argv: list[str]) -> None:
    """subprocess 없이 현재 프로세스에서 Python 스크립트를 직접 실행한다.

    importlib으로 모듈을 로드한 뒤 main()을 호출하므로
    새 프로세스 기동 비용 없이 인수를 그대로 전달할 수 있다.
    surya/json_structure처럼 프로세스 격리가 불필요한 단계에 사용한다.
    """
    mod_name = f"_pipeline_{script_path.parent.name}_{script_path.stem}"
    print("[CALL]", script_path.name, " ".join(shlex.quote(a) for a in argv), flush=True)
    spec = importlib.util.spec_from_file_location(mod_name, str(script_path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    old_argv = sys.argv
    sys.argv = [str(script_path)] + argv
    try:
        spec.loader.exec_module(mod)
        mod.main()
    finally:
        sys.argv = old_argv
        sys.modules.pop(mod_name, None)


def choose_numbered_output(out_dir: Path, pdf_stem: str) -> tuple[Path, int]:
    patt = re.compile(rf"^(?P<num>\d+)\.{re.escape(pdf_stem)}\.json$")
    max_num = 0
    for p in out_dir.glob("*.json"):
        m = patt.match(p.name)
        if m:
            max_num = max(max_num, int(m.group("num")))
    next_num = max_num + 1
    return out_dir / f"{next_num}.{pdf_stem}.json", next_num


def make_document_id(pdf_stem: str, run_num: int) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z가-힣]+", "_", pdf_stem).strip("_")
    if not cleaned:
        cleaned = "document"
    return f"doc_{run_num}_{cleaned}"


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Run OCR pipeline end-to-end for one PDF (GPU).")
    ap.add_argument("--pdf-path", required=True, help="입력 PDF 경로")
    ap.add_argument(
        "--output-dir",
        default=str(PROJECT_ROOT / "json_structure"),
        help="최종 JSON 저장 폴더",
    )
    ap.add_argument("--dpi", type=int, default=200, help="PDF 렌더 DPI")
    ap.add_argument("--layout-threshold", type=float, default=0.5, help="레이아웃 score 임계값")
    ap.add_argument("--layout-device", type=str, default="gpu:0", help="Paddle 레이아웃 디바이스 (기본: gpu:0)")
    ap.add_argument("--table-long-side", type=int, default=2000, help="table crop 긴 변 제한")
    ap.add_argument("--y-tol", type=float, default=4.0, help="surya line 합치기 y tolerance")
    ap.add_argument("--torch-device", type=str, default="cuda", help="surya torch device (기본: cuda)")
    ap.add_argument(
        "--debug-mode",
        type=str,
        choices=["full", "mask-only", "none"],
        default="mask-only",
        help="ppstructure 디버그 저장 모드",
    )
    ap.add_argument("--document-id", type=str, default="", help="최종 JSON document_id (기본: 자동생성)")
    ap.add_argument("--keep-intermediate", action="store_true", help="중간 산출물(temp)을 삭제하지 않고 유지")
    return ap.parse_args()


def run_ocr(
    pdf_path: Path,
    document_id: str = "",
    layout_device: str = "gpu:0",
    torch_device: str = "cuda",
    dpi: int = 200,
    layout_threshold: float = 0.5,
    table_long_side: int = 2000,
    y_tol: float = 4.0,
    debug_mode: str = "none",
) -> dict:
    """OCR 파이프라인 실행 → 결과 dict 반환. worker에서 직접 호출하는 진입점."""
    import json as _json

    pdf_path = Path(pdf_path).expanduser().resolve()
    if not pdf_path.exists():
        raise FileNotFoundError(f"pdf not found: {pdf_path}")

    tmp_root = PROJECT_ROOT / ".pipeline_tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="run_", dir=tmp_root))

    opencv_out_dir = work_dir / "opencv"
    surya_raw_dir  = work_dir / "surya_raw"
    merged_out_dir = work_dir / "merged"
    final_json     = work_dir / "final.json"

    doc_id = document_id.strip() or re.sub(r"[^0-9A-Za-z가-힣]+", "_", pdf_path.stem).strip("_") or "document"

    try:
        run_cmd(
            [
                sys.executable,
                str(PPSTRUCTURE_RUNNER),
                "--pdf-path",         str(pdf_path),
                "--out-dir",          str(opencv_out_dir),
                "--dpi",              str(dpi),
                "--layout-threshold", str(layout_threshold),
                "--layout-device",    layout_device,
                "--table-long-side",  str(table_long_side),
                "--debug-mode",       debug_mode,
            ],
            cwd=PROJECT_ROOT,
        )

        run_module(
            SURYA_RUNNER,
            [
                "--tables-dir",       str(opencv_out_dir / "tables"),
                "--pp-cells-dir",     str(opencv_out_dir / "opencv_cells"),
                "--surya-out-dir",    str(surya_raw_dir),
                "--out-dir",          str(merged_out_dir),
                "--y-tol",            str(y_tol),
                "--torch-device",     torch_device,
                "--cancel-mask-root", str(opencv_out_dir / "debug"),
                "--overwrite",
            ],
        )

        run_module(
            JSON_RUNNER,
            [
                "--merged-dir",  str(merged_out_dir),
                "--out",         str(final_json),
                "--document-id", doc_id,
            ],
        )

        return _json.loads(final_json.read_text(encoding="utf-8"))

    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def main() -> None:
    args = parse_args()

    pdf_path = Path(args.pdf_path).expanduser().resolve()
    if not pdf_path.exists():
        raise FileNotFoundError(f"pdf not found: {pdf_path}")
    if pdf_path.suffix.lower() != ".pdf":
        raise ValueError(f"input is not a PDF: {pdf_path}")

    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    final_out_path, run_num = choose_numbered_output(output_dir, pdf_path.stem)
    document_id = args.document_id.strip() or make_document_id(pdf_path.stem, run_num)

    tmp_root = PROJECT_ROOT / ".pipeline_tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="run_", dir=tmp_root))

    opencv_out_dir = work_dir / "opencv"
    surya_raw_dir = work_dir / "surya_raw"
    merged_out_dir = work_dir / "merged"
    temp_final_json = work_dir / "final.json"

    success = False
    try:
        run_cmd(
            [
                sys.executable,
                str(PPSTRUCTURE_RUNNER),
                "--pdf-path", str(pdf_path),
                "--out-dir", str(opencv_out_dir),
                "--dpi", str(args.dpi),
                "--layout-threshold", str(args.layout_threshold),
                "--layout-device", args.layout_device,
                "--table-long-side", str(args.table_long_side),
                "--debug-mode", args.debug_mode,
            ],
            cwd=PROJECT_ROOT,
        )

        run_module(
            SURYA_RUNNER,
            [
                "--tables-dir", str(opencv_out_dir / "tables"),
                "--pp-cells-dir", str(opencv_out_dir / "opencv_cells"),
                "--surya-out-dir", str(surya_raw_dir),
                "--out-dir", str(merged_out_dir),
                "--y-tol", str(args.y_tol),
                "--torch-device", args.torch_device,
                "--cancel-mask-root", str(opencv_out_dir / "debug"),
                "--overwrite",
            ],
        )

        run_module(
            JSON_RUNNER,
            [
                "--merged-dir", str(merged_out_dir),
                "--out", str(temp_final_json),
                "--document-id", document_id,
            ],
        )

        shutil.move(str(temp_final_json), str(final_out_path))
        print(f"[OK] final json: {final_out_path}")
        success = True
    finally:
        if success and not args.keep_intermediate:
            shutil.rmtree(work_dir, ignore_errors=True)
            print("[OK] intermediate outputs removed")
        else:
            print(f"[INFO] intermediate outputs kept: {work_dir}")


if __name__ == "__main__":
    main()
