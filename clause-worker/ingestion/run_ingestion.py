"""
전체 ingestion 실행 스크립트.
사용법: python -m ingestion.run_ingestion
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ingestion.parser import parse_document
from ingestion.loader import load_document
from ingestion.embedder import run as run_embedder

DATABASE_DIR = Path(__file__).resolve().parent.parent / "data"


def run() -> None:
    doc_files = sorted(DATABASE_DIR.glob("*.doc"))

    if not doc_files:
        print(f"data/ 폴더에 .doc 파일이 없습니다. ({DATABASE_DIR})")
        return

    print(f"총 {len(doc_files)}개 파일 처리 시작\n")

    total_chunks = 0
    for file_path in doc_files:
        print(f"파일: {file_path.name}")
        try:
            doc = parse_document(file_path)
            print(f"  → {doc.doc_type} / {doc.title} / chunk {len(doc.chunks)}개")
            _, chunk_ids = load_document(doc)
            total_chunks += len(chunk_ids)
        except Exception as e:
            print(f"  오류: {e}")

    print(f"\n문서 적재 완료: 총 {total_chunks}개 chunk")
    print("\n임베딩 시작...")
    run_embedder()


if __name__ == "__main__":
    run()
