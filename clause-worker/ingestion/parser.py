"""
.doc 파일 파싱 및 조문/섹션 단위 분할.
rag-poisonpill/ingestion/parser.py 기반, clause-worker 스키마에 맞게 단순화.
"""
import re
import hashlib
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import tiktoken

_tokenizer = tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    """텍스트의 cl100k_base 토큰 수 반환."""
    return len(_tokenizer.encode(text))


@dataclass
class ParsedChunk:
    content: str
    chunk_index: int = 0


@dataclass
class ParsedDocument:
    title: str           # source_name (예: 주택임대차보호법)
    doc_type: str        # 'law' | 'enforcement_decree' | 'precedent'
    content: str         # 원문 전체 (source_document.content)
    content_hash: str    # 중복 적재 방지용 SHA-256
    file_name: str
    chunks: list[ParsedChunk] = field(default_factory=list)


# ─────────────────────────────────────────
# 1. 파일 메타 정보 추출 (파일명 파싱)
# ─────────────────────────────────────────

LAW_NAME_MAP = {
    "민법_임대차": "민법",
    "민법2":      "민법",
}


def parse_file_meta(file_path: Path) -> dict:
    """파일명에서 doc_type과 title을 추출해 반환.

    파일명 규칙:
      - `*_판례` → precedent
      - `*(대통령령)*` → enforcement_decree
      - `*(법률)*` → law
    """
    name = file_path.stem

    if name.endswith("_판례"):
        return {"doc_type": "precedent", "title": name.replace("_판례", "")}

    if "대통령령" in name:
        law_name = re.match(r'^(.+?)\(', name)
        return {
            "doc_type": "enforcement_decree",
            "title": law_name.group(1).strip() if law_name else name,
        }

    if "법률" in name:
        law_name = re.match(r'^(.+?)\(', name)
        raw = law_name.group(1).strip() if law_name else name
        return {"doc_type": "law", "title": LAW_NAME_MAP.get(raw, raw)}

    return {"doc_type": "unknown", "title": name}


# ─────────────────────────────────────────
# 2. .doc → 텍스트 추출
# ─────────────────────────────────────────

def extract_text(file_path: Path, tmp_dir: Path = Path("/tmp/docparse")) -> str:
    """LibreOffice로 .doc 파일을 텍스트로 변환해 반환. 변환 결과는 tmp_dir에 캐싱."""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    txt_path = tmp_dir / file_path.with_suffix(".txt").name

    if not txt_path.exists():
        result = subprocess.run(
            ["libreoffice", "--headless", "--convert-to", "txt",
             str(file_path), "--outdir", str(tmp_dir)],
            capture_output=True, timeout=60,
        )
        if result.returncode != 0:
            raise RuntimeError(f"LibreOffice 변환 실패: {file_path.name}")

    return txt_path.read_text(encoding="utf-8", errors="ignore").strip()


# ─────────────────────────────────────────
# 3. 법률/시행령: 조문 단위 분할
# ─────────────────────────────────────────

def split_law(text: str) -> list[ParsedChunk]:
    """법률/시행령 전문을 조문(제N조) 단위로 분할. 512토큰 초과 시 항 단위로 재분할."""
    # (?m)^ anchor: 줄 시작에 위치한 조문 헤더만 split 기준으로 인식 (본문 내 인용 제외)
    pattern = r'(?m)^[ \t]*(제\d+조(?:의\d+)?)\s*(\([^)]*\))?'
    parts = re.split(pattern, text)

    chunks: list[ParsedChunk] = []
    i = 1
    while i + 2 <= len(parts):
        article_num   = (parts[i]   or "").strip()
        article_title = (parts[i+1] or "").strip().strip("()")
        body          = (parts[i+2] if i+2 < len(parts) else "").strip()
        i += 3

        if not article_num or not body or re.match(r'^삭제', body):
            continue

        body = re.sub(r'\[전문개정[^\]]*\]', '', body).strip()
        body = re.sub(r'\[본조신설[^\]]*\]', '', body).strip()

        content = (
            f"{article_num}({article_title}) {body}" if article_title
            else f"{article_num} {body}"
        ).strip()

        if count_tokens(content) > 512:
            sub_chunks = _split_by_항(article_num, article_title, body)
            for sub in sub_chunks:
                chunks.append(ParsedChunk(content=sub, chunk_index=len(chunks)))
        else:
            chunks.append(ParsedChunk(content=content, chunk_index=len(chunks)))

    return chunks


def _split_by_항(article_num: str, article_title: str | None, body: str) -> list[str]:
    """조문 본문을 ①②③ 항 단위로 분할. 항이 없으면 본문 그대로 반환."""
    prefix = f"{article_num}({article_title})" if article_title else article_num
    항_pattern = r'([①②③④⑤⑥⑦⑧⑨⑩])'
    parts = re.split(항_pattern, body)

    result = []
    intro = parts[0].strip()
    if intro:
        result.append(f"{prefix} {intro}")

    i = 1
    while i + 1 <= len(parts):
        항_num  = parts[i]
        항_body = (parts[i+1] if i+1 < len(parts) else "").strip()
        i += 2

        if not 항_body:
            continue

        content = f"{prefix} {항_num} {항_body}"
        if count_tokens(content) > 512:
            result.extend(_split_by_tokens(content, max_tokens=450))
        else:
            result.append(content)

    return result if result else [f"{prefix} {body}"]


# ─────────────────────────────────────────
# 4. 판례: 섹션 단위 분할
# ─────────────────────────────────────────

_SKIP_SECTIONS = {"원고, 상고인", "피고, 피상고인", "원심판결", "전 문"}


def split_precedent(text: str) -> list[ParsedChunk]:
    """판례 전문을 【판시사항】 등 섹션 단위로 분할. 450토큰 초과 시 단락 단위로 재분할."""
    pattern = r'(【[^】]+】)'
    parts = re.split(pattern, text)

    chunks: list[ParsedChunk] = []
    i = 1
    while i + 1 <= len(parts):
        section_type = parts[i].strip("【】").strip()
        body = (parts[i+1] if i+1 < len(parts) else "").strip()
        i += 2

        if not body or section_type in _SKIP_SECTIONS:
            continue

        if count_tokens(body) > 450:
            for sub in _split_by_paragraph(body, max_tokens=450):
                chunks.append(ParsedChunk(content=sub, chunk_index=len(chunks)))
        else:
            chunks.append(ParsedChunk(content=body, chunk_index=len(chunks)))

    return chunks


def _split_by_paragraph(text: str, max_tokens: int = 450) -> list[str]:
    """빈 줄 기준으로 단락 분할. max_tokens 초과 단락은 문장 단위로 재분할."""
    paragraphs = [p.strip() for p in re.split(r'\n{2,}', text) if p.strip()]
    result = []
    current = ""
    for para in paragraphs:
        if count_tokens(para) > max_tokens:
            if current:
                result.append(current.strip())
                current = ""
            result.extend(_split_by_tokens(para, max_tokens))
            continue
        candidate = (current + "\n\n" + para).strip() if current else para
        if current and count_tokens(candidate) > max_tokens:
            result.append(current.strip())
            current = para
        else:
            current = candidate
    if current:
        result.append(current.strip())
    return result


def _split_by_tokens(text: str, max_tokens: int = 450) -> list[str]:
    """문장 단위로 텍스트를 분할해 각 chunk가 max_tokens 이하가 되도록 조합."""
    sentences = re.split(r'(?<=[다\.。])\s+', text)
    result = []
    current = ""
    for sent in sentences:
        candidate = (current + " " + sent).strip() if current else sent
        if current and count_tokens(candidate) > max_tokens:
            result.append(current.strip())
            current = sent
        else:
            current = candidate
    if current:
        result.append(current.strip())
    return result if result else [text]


# ─────────────────────────────────────────
# 5. 전체 파싱 진입점
# ─────────────────────────────────────────

def parse_document(file_path: Path) -> ParsedDocument:
    """파일 경로를 받아 ParsedDocument로 변환하는 진입점. doc_type에 따라 분할 전략 선택."""
    meta = parse_file_meta(file_path)
    full_text = extract_text(file_path)
    content_hash = hashlib.sha256(full_text.encode()).hexdigest()

    if meta["doc_type"] in ("law", "enforcement_decree"):
        chunks = split_law(full_text)
    elif meta["doc_type"] == "precedent":
        chunks = split_precedent(full_text)
    else:
        chunks = [
            ParsedChunk(content=sub, chunk_index=i)
            for i, sub in enumerate(_split_by_paragraph(full_text))
        ]

    return ParsedDocument(
        title=meta["title"],
        doc_type=meta["doc_type"],
        content=full_text,
        content_hash=content_hash,
        file_name=file_path.name,
        chunks=chunks,
    )
