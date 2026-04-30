"""
.doc 파일 파싱 및 조문/섹션 단위 분할.
rag-poisonpill/ingestion/parser.py 기반, clause-worker 스키마에 맞게 단순화.
"""
import os
import re
import hashlib
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import tiktoken
from sentence_transformers import SentenceTransformer

_tokenizer = tiktoken.get_encoding("cl100k_base")
_embed_model: SentenceTransformer | None = None
_EMBED_MODEL_NAME = os.environ.get("EMBED_MODEL", "intfloat/multilingual-e5-large")


def count_tokens(text: str) -> int:
    """텍스트의 cl100k_base 토큰 수 반환."""
    return len(_tokenizer.encode(text))


def _get_embed_model() -> SentenceTransformer:
    """시멘틱 청킹용 임베딩 모델. 최초 호출 시 한 번만 로딩."""
    global _embed_model
    if _embed_model is None:
        _embed_model = SentenceTransformer(_EMBED_MODEL_NAME)
    return _embed_model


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

        if not article_num or not body:
            continue
        # 삭제·생략 조문, 범위 생략(부터 제N조까지 생략), 이동 조문 제외
        if (re.match(r'^(삭제|생략)', body)
                or re.match(r'^부터\s+제\d+조', body)
                or re.match(r'^\[제\d+조(?:의\d+)?로 이동', body)):
            continue

        body = re.sub(r'\[전문개정[^\]]*\]', '', body).strip()
        body = re.sub(r'\[본조신설[^\]]*\]', '', body).strip()

        # 주석 제거 후 본문이 비면 스킵
        if not body:
            continue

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

# 원고/피고 당사자 정보·원심판결·전문은 법적 판단 내용이 아니므로 제외
_SKIP_SECTION_RE = re.compile(r'^(원고|피고|원심판결|전\s*문)')


def split_precedent(text: str) -> list[ParsedChunk]:
    """판례 전문을 【판시사항】 등 섹션 단위로 분할.
    450토큰 초과 시 법률 계층 번호(1./가.) 기반으로 분할하고, 그래도 길면 시멘틱 청킹.
    """
    pattern = r'(【[^】]+】)'
    parts = re.split(pattern, text)

    chunks: list[ParsedChunk] = []
    i = 1
    while i + 1 <= len(parts):
        section_type = parts[i].strip("【】").strip()
        body = (parts[i+1] if i+1 < len(parts) else "").strip()
        i += 2

        if not body or _SKIP_SECTION_RE.match(section_type):
            continue

        if count_tokens(body) > 450:
            for sub in _split_by_legal_hierarchy(body, max_tokens=450):
                chunks.append(ParsedChunk(content=sub, chunk_index=len(chunks)))
        else:
            chunks.append(ParsedChunk(content=body, chunk_index=len(chunks)))

    return chunks


# ─────────────────────────────────────────
# 5. 긴 섹션 분할: 법률 계층 번호 → 시멘틱 청킹
# ─────────────────────────────────────────

def _split_by_legal_hierarchy(text: str, max_tokens: int = 450) -> list[str]:
    """판례 이 유 등 긴 섹션을 법률 문서 계층 번호로 분할.

    1단계: '1.' '2.' 숫자 항목
    2단계: '가.' '나.' 한글 항목
    3단계: 여전히 길면 시멘틱 청킹
    """
    num_pattern = r'(?m)^(\d+)\.\s+'
    if re.search(num_pattern, text):
        sections = re.split(num_pattern, text)
        result = []
        # 첫 번째 섹션(번호 이전 intro)은 다음 청크에 붙임 - 단독으로 너무 짧을 수 있음
        pending_prefix = sections[0].strip()

        i = 1
        while i + 1 < len(sections):
            content = sections[i + 1].strip()
            if not content:
                i += 2
                continue
            header = f"{sections[i]}."
            body = (pending_prefix + "\n" + content) if pending_prefix else content
            pending_prefix = ""
            full = f"{header} {body}"
            if count_tokens(full) > max_tokens:
                result.extend(_split_by_letter_items(full, max_tokens))
            else:
                result.append(full)
            i += 2

        # 번호 항목이 하나도 없으면 intro만 남음
        if pending_prefix and not result:
            result.append(pending_prefix)

        if result:
            return result

    return _split_by_letter_items(text, max_tokens)


def _split_by_letter_items(text: str, max_tokens: int = 450) -> list[str]:
    """'가.' '나.' '다.' 항목 기준 분할. 구조 없으면 시멘틱 청킹으로 위임."""
    letter_pattern = r'(?m)^([가-힣])\.\s+'
    if not re.search(letter_pattern, text):
        if count_tokens(text) > max_tokens:
            return _semantic_chunk(text, max_tokens)
        return [text]

    sections = re.split(letter_pattern, text)
    result = []
    pending_prefix = sections[0].strip()

    i = 1
    while i + 1 < len(sections):
        content = sections[i + 1].strip()
        if not content:
            i += 2
            continue
        body = (pending_prefix + "\n" + content) if pending_prefix else content
        pending_prefix = ""
        full = f"{sections[i]}. {body}"
        if count_tokens(full) > max_tokens:
            result.extend(_semantic_chunk(full, max_tokens))
        else:
            result.append(full)
        i += 2

    if pending_prefix and not result:
        result.append(pending_prefix)

    return result


def _semantic_chunk(text: str, max_tokens: int = 450) -> list[str]:
    """임베딩 유사도 기반 시멘틱 청킹.

    구조적 분할(1./가.)로도 max_tokens를 넘는 긴 서술형 섹션에만 적용.
    줄 단위로 임베딩 후 인접 줄 간 유사도 하위 25% 지점을 경계로 판단.
    """
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) <= 2:
        return _split_by_tokens(text, max_tokens)

    model = _get_embed_model()
    embeddings = model.encode(
        [f"passage: {l}" for l in lines],
        normalize_embeddings=True,
        show_progress_bar=False,
    )

    sims = [float(np.dot(embeddings[i], embeddings[i + 1])) for i in range(len(embeddings) - 1)]
    threshold = float(np.percentile(sims, 25))

    chunks: list[str] = []
    current: list[str] = []
    current_tok = 0

    for i, line in enumerate(lines):
        tok = count_tokens(line)
        is_boundary = i > 0 and sims[i - 1] < threshold and current_tok >= 30
        would_overflow = bool(current) and current_tok + tok > max_tokens

        if is_boundary or would_overflow:
            chunks.append("\n".join(current))
            current, current_tok = [line], tok
        else:
            current.append(line)
            current_tok += tok

    if current:
        chunks.append("\n".join(current))

    return chunks or [text]


# ─────────────────────────────────────────
# 6. 공통 유틸
# ─────────────────────────────────────────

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
    # '[가-힣]다.' 패턴: 앞 음절이 있는 종결형(한다./이다.)만 분리
    # 단독 '다.' '나.' '가.' 목록 번호는 앞 음절이 없으므로 매칭 안 됨
    sentences = re.split(r'(?<=[가-힣]다\.)\s+', text)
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
# 7. 전체 파싱 진입점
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
