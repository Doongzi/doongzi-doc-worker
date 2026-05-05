"""
.doc 파일 파싱 및 조문/섹션 단위 분할.
"""
import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import tiktoken

_tokenizer = tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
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
    """파일명에서 doc_type과 title을 추출.

    파일명 규칙:
      - `*_판례` → precedent
      - `*(대통령령)*` → enforcement_decree
      - `*(법률)*` → law
    """
    name = file_path.stem

    if name.endswith("_판례"):
        return {"doc_type": "precedent", "title": name.replace("_판례", "")}

    if "대통령령" in name:
        m = re.match(r'^(.+?)\(', name)
        return {"doc_type": "enforcement_decree", "title": m.group(1).strip() if m else name}

    if "법률" in name:
        m = re.match(r'^(.+?)\(', name)
        raw = m.group(1).strip() if m else name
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
# 3. 문서 전처리: 노이즈 제거
# ─────────────────────────────────────────

def clean_text(doc_type: str, text: str) -> str:
    """청킹 전 검색 가치 없는 내용 제거.

    법령  : 부칙 섹션 전체 (시행일·개정사항은 검색 대상 아님)
    판례  : (출처 : ...) 푸터 라인
    """
    if doc_type in ("law", "enforcement_decree"):
        m = re.search(r'(?m)^[ \t]*부\s*칙\b', text)
        if m:
            text = text[:m.start()].rstrip()

    elif doc_type == "precedent":
        text = re.sub(r'\(출처\s*:[^)]*\)', '', text).strip()

    return text


# ─────────────────────────────────────────
# 4. 법률/시행령: 조 → 항 → 호 단위 분할
# ─────────────────────────────────────────

_LAW_MAX_TOKENS = 800


def split_law(text: str, title: str = "") -> list[ParsedChunk]:
    """조문 단위 분할. 800토큰 초과 시 항 단위, 항도 초과 시 호 단위로 세분.

    각 chunk 첫 줄에 [법령명 제N조(제목)] 형식의 메타 prefix를 붙인다.
    """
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
        if (re.match(r'^(삭제|생략)', body)
                or re.match(r'^부터\s+제\d+조', body)
                or re.match(r'^\[제\d+조(?:의\d+)?로 이동', body)):
            continue

        body = re.sub(r'\[전문개정[^\]]*\]', '', body).strip()
        body = re.sub(r'\[본조신설[^\]]*\]', '', body).strip()
        if not body:
            continue

        article_label = f"{article_num}({article_title})" if article_title else article_num
        meta = f"[{title} {article_label}]" if title else f"[{article_label}]"
        content = f"{meta}\n{body}"

        if count_tokens(content) <= _LAW_MAX_TOKENS:
            chunks.append(ParsedChunk(content=content, chunk_index=len(chunks)))
        else:
            for sub in _split_article_by_항(body, title, article_label):
                chunks.append(ParsedChunk(content=sub, chunk_index=len(chunks)))

    return chunks


def _split_article_by_항(body: str, title: str, article_label: str) -> list[str]:
    """조문 본문을 ①②③ 항 단위로 분할. 항도 초과하면 호 단위로 세분."""
    항_pattern = r'([①②③④⑤⑥⑦⑧⑨⑩])'
    parts = re.split(항_pattern, body)

    meta_article = f"[{title} {article_label}]" if title else f"[{article_label}]"
    result = []

    # 항 번호 이전 도입문 (항이 없으면 body 전체)
    intro = parts[0].strip()
    if intro:
        intro_content = f"{meta_article}\n{intro}"
        if count_tokens(intro_content) <= _LAW_MAX_TOKENS:
            result.append(intro_content)
        else:
            result.extend(_split_by_paragraph(intro, _LAW_MAX_TOKENS, meta=meta_article))

    항_index = 1
    i = 1
    while i + 1 <= len(parts):
        항_sym  = parts[i]
        항_body = (parts[i+1] if i+1 < len(parts) else "").strip()
        i += 2
        if not 항_body:
            continue

        항_label = f"{article_label} 제{항_index}항"
        meta = f"[{title} {항_label}]" if title else f"[{항_label}]"
        content = f"{meta}\n{항_sym} {항_body}"
        항_index += 1

        if count_tokens(content) <= _LAW_MAX_TOKENS:
            result.append(content)
        else:
            result.extend(_split_항_by_호(항_body, title, 항_label, 항_sym))

    if not result:
        result.append(f"{meta_article}\n{body}")

    return result


def _split_항_by_호(항_body: str, title: str, 항_label: str, 항_sym: str) -> list[str]:
    """항 본문을 호(1. 2. / 가. 나.) 단위로 분할. 도입문은 모든 호 chunk에 반복."""
    호_pattern = r'(?m)^(\d+\.|[가-힣]\.)\s+'
    meta_항 = f"[{title} {항_label}]" if title else f"[{항_label}]"

    if not re.search(호_pattern, 항_body):
        return _split_by_paragraph(f"{항_sym} {항_body}", _LAW_MAX_TOKENS, meta=meta_항)

    parts = re.split(호_pattern, 항_body)
    intro = parts[0].strip()  # '다음 각 호의 어느 하나에 해당하는 경우에는...'
    result = []
    호_index = 1

    i = 1
    while i + 1 < len(parts):
        호_mark = parts[i].strip()
        호_body = (parts[i+1] if i+1 < len(parts) else "").strip()
        i += 2
        if not 호_body:
            continue

        호_label = f"{항_label} 제{호_index}호"
        meta_호 = f"[{title} {호_label}]" if title else f"[{호_label}]"
        # 도입문을 모든 호에 반복해야 각 chunk가 독립적으로 해석 가능
        intro_line = f"{항_sym} {intro}\n" if intro else ""
        호_text = f"{intro_line}{호_mark} {호_body}"
        content = f"{meta_호}\n{호_text}"

        if count_tokens(content) <= _LAW_MAX_TOKENS:
            result.append(content)
        else:
            result.extend(_split_by_paragraph(호_text, _LAW_MAX_TOKENS, meta=meta_호))
        호_index += 1

    return result if result else [f"{meta_항}\n{항_sym} {항_body}"]


# ─────────────────────────────────────────
# 5. 판례: 섹션 → 숫자항목 → 한글항목 → 문단 단위 분할
# ─────────────────────────────────────────

# 원고/피고 당사자 정보·원심판결·전문은 법적 판단 내용이 아니므로 제외
_SKIP_SECTION_RE = re.compile(r'^(원고|피고|원심판결|전\s*문)')

# 검색 가치가 높은 섹션은 더 큰 토큰 한도로 보존.
# 키는 공백 제거 후 비교하므로 "이 유"/"이유" 모두 매칭됨 (split_precedent 참고)
_SECTION_MAX_TOKENS: dict[str, int] = {
    "판시사항": 1000,
    "판결요지": 1000,
    "참조조문": 1000,
    "참조판례": 1000,
    "주문":      800,
    "이유":      900,
    "사실관계":  900,
}
_DEFAULT_SECTION_MAX = 900


def split_precedent(text: str, case_number: str = "") -> list[ParsedChunk]:
    """【섹션】 단위 분할. 섹션별 토큰 한도 초과 시 쟁점/문단 단위로 세분.

    각 chunk 첫 줄에 [사건번호 / 섹션명] 형식의 메타 prefix를 붙인다.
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

        # "이 유" → "이유" 등 공백 변형을 통일해서 조회
        section_key = re.sub(r'\s+', '', section_type)
        max_tok = _SECTION_MAX_TOKENS.get(section_key, _DEFAULT_SECTION_MAX)
        meta = f"[{case_number} / {section_type}]" if case_number else f"[{section_type}]"
        content = f"{meta}\n{body}"

        if count_tokens(content) <= max_tok:
            chunks.append(ParsedChunk(content=content, chunk_index=len(chunks)))
        else:
            for sub in _split_precedent_body(body, meta, max_tok):
                chunks.append(ParsedChunk(content=sub, chunk_index=len(chunks)))

    return chunks


def _split_precedent_body(body: str, meta: str, max_tokens: int) -> list[str]:
    """판례 섹션 본문을 숫자 항목 → 한글 항목 → 문단 순으로 분할."""
    num_pattern = r'(?m)^(\d+)\.\s+'
    if re.search(num_pattern, body):
        parts = re.split(num_pattern, body)
        result = []
        intro = parts[0].strip()

        i = 1
        while i + 1 < len(parts):
            num = parts[i]
            content = (parts[i+1] if i+1 < len(parts) else "").strip()
            i += 2
            if not content:
                continue

            # 서두는 첫 번째 항목에만 붙임
            intro_line = f"{intro}\n" if (intro and not result) else ""
            item_body = f"{intro_line}{num}. {content}"
            full = f"{meta}\n{item_body}"

            if count_tokens(full) <= max_tokens:
                result.append(full)
            else:
                result.extend(_split_by_letter_items(content, meta, f"{num}.", max_tokens))

        if result:
            return result

    # 한글 항목 직접 시도
    letter_pattern = r'(?m)^([가-힣])\.\s+'
    if re.search(letter_pattern, body):
        return _split_by_letter_items(body, meta, "", max_tokens)

    # 문단 단위 분할
    return _split_by_paragraph(body, max_tokens, meta=meta)


def _split_by_letter_items(body: str, meta: str, parent_label: str, max_tokens: int) -> list[str]:
    """가./나./다. 항목 기준 분할. 상위 번호+도입문을 모든 chunk 앞에 유지."""
    letter_pattern = r'(?m)^([가-힣])\.\s+'
    parts = re.split(letter_pattern, body)

    intro = parts[0].strip()
    # 상위 숫자 번호와 도입문을 한 줄로 조합해 계층 순서 보존
    parent_context = f"{parent_label} {intro}".strip() if parent_label else intro
    result = []

    i = 1
    while i + 1 < len(parts):
        letter = parts[i]
        content = (parts[i+1] if i+1 < len(parts) else "").strip()
        i += 2
        if not content:
            continue

        header = f"{parent_context}\n" if parent_context else ""
        item_body = f"{header}{letter}. {content}"

        if count_tokens(f"{meta}\n{item_body}") <= max_tokens:
            result.append(f"{meta}\n{item_body}")
        else:
            result.extend(_split_by_paragraph(item_body, max_tokens, meta=meta))

    if not result and intro:
        # 한글 항목이 없는 경우: intro = 섹션 전체. 길면 문단 분할로 위임
        labeled = f"{parent_label} {intro}".strip() if parent_label else intro
        full = f"{meta}\n{labeled}"
        if count_tokens(full) <= max_tokens:
            result.append(full)
        else:
            result.extend(_split_by_paragraph(intro, max_tokens, meta=meta))

    return result


# ─────────────────────────────────────────
# 6. 공통 유틸: 문단 → 줄 → 토큰 윈도우 분할
# ─────────────────────────────────────────

def _split_by_paragraph(body: str, max_tokens: int, meta: str = "") -> list[str]:
    """빈 줄 기준 문단 분할. meta가 있으면 모든 chunk에 prefix로 붙임."""
    meta_tok = (count_tokens(meta) + 1) if meta else 0
    limit = max_tokens - meta_tok

    def _wrap(text: str) -> str:
        return f"{meta}\n{text}" if meta else text

    paragraphs = [p.strip() for p in re.split(r'\n{2,}', body) if p.strip()]
    result = []
    current = ""

    for para in paragraphs:
        if count_tokens(para) > limit:
            if current:
                result.append(_wrap(current))
                current = ""
            result.extend(_split_by_lines(para, max_tokens, meta=meta))
            continue

        candidate = (current + "\n\n" + para).strip() if current else para
        if current and count_tokens(candidate) > limit:
            result.append(_wrap(current))
            current = para
        else:
            current = candidate

    if current:
        result.append(_wrap(current))

    return result or [_wrap(body)]


def _split_by_lines(body: str, max_tokens: int, meta: str = "") -> list[str]:
    """줄 단위 분할. meta가 있으면 모든 chunk에 prefix로 붙임. 단일 줄 초과 시 문장→토큰 순 절단."""
    meta_tok = (count_tokens(meta) + 1) if meta else 0
    limit = max_tokens - meta_tok

    def _wrap(text: str) -> str:
        return f"{meta}\n{text}" if meta else text

    result = []
    current = ""
    current_tok = 0

    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        tok = count_tokens(line)

        if tok > limit:
            if current:
                result.append(_wrap(current))
                current, current_tok = "", 0
            for piece in _split_long_line(line, limit):
                result.append(_wrap(piece))
            continue

        if current and current_tok + tok > limit:
            result.append(_wrap(current))
            current, current_tok = line, tok
        else:
            current = (current + "\n" + line).strip() if current else line
            current_tok += tok

    if current:
        result.append(_wrap(current))

    return result or [_wrap(body)]


def _split_long_line(line: str, max_tokens: int) -> list[str]:
    """한 줄이 max_tokens를 초과할 때 아래 순서로 분리를 시도한다.
    1단계: 한국어 종결어미 '다.' 기준 (문장 경계)
    2단계: 쉼표 기준 (절 경계) — 1단계로 분리 불가 시
    3단계: 토큰 경계 강제 절단 — 위 모두 실패 시
    """
    # 1단계: '다.' 문장 종결어미
    result = _combine_segments(
        re.split(r'(?<=[가-힣]다)\.\s+', line),
        restore_suffix=".",
        max_tokens=max_tokens,
    )
    if result:
        return result

    # 2단계: 쉼표 절 경계
    result = _combine_segments(
        re.split(r',\s+', line),
        restore_suffix=",",
        max_tokens=max_tokens,
    )
    if result:
        return result

    # 3단계: 토큰 경계 강제 절단
    return _force_split_by_tokens(line, max_tokens)


def _combine_segments(parts: list[str], restore_suffix: str, max_tokens: int) -> list[str]:
    """re.split으로 분리된 조각들을 max_tokens 이하로 합쳐 반환.
    분리가 의미 없으면(조각 1개) 빈 리스트 반환.
    """
    if len(parts) <= 1:
        return []

    # 소비된 구분자를 이전 조각에 복원 (마지막 조각 제외)
    segments = [s + restore_suffix if i < len(parts) - 1 else s for i, s in enumerate(parts)]

    result = []
    current = ""
    current_tok = 0

    for seg in segments:
        tok = count_tokens(seg)
        if tok > max_tokens:
            if current:
                result.append(current)
                current, current_tok = "", 0
            result.extend(_force_split_by_tokens(seg, max_tokens))
            continue
        if current and current_tok + tok > max_tokens:
            result.append(current)
            current, current_tok = seg, tok
        else:
            current = (current + " " + seg).strip() if current else seg
            current_tok += tok

    if current:
        result.append(current)

    return result


def _force_split_by_tokens(text: str, max_tokens: int) -> list[str]:
    """토큰 경계 강제 절단. BPE 분할로 인한 � 아티팩트를 제거한다."""
    tokens = _tokenizer.encode(text)
    result = []
    for start in range(0, len(tokens), max_tokens):
        piece = _tokenizer.decode(tokens[start:start + max_tokens])
        piece = piece.replace('�', '').strip()
        if piece:
            result.append(piece)
    return result or [text]


# ─────────────────────────────────────────
# 7. 전체 파싱 진입점
# ─────────────────────────────────────────

def parse_document(file_path: Path) -> ParsedDocument:
    """파일 경로를 받아 ParsedDocument로 변환. doc_type에 따라 분할 전략 선택."""
    meta = parse_file_meta(file_path)
    full_text = extract_text(file_path)
    full_text = clean_text(meta["doc_type"], full_text)
    content_hash = hashlib.sha256(full_text.encode()).hexdigest()

    if meta["doc_type"] in ("law", "enforcement_decree"):
        chunks = split_law(full_text, title=meta["title"])
    elif meta["doc_type"] == "precedent":
        chunks = split_precedent(full_text, case_number=meta["title"])
    else:
        raw_chunks = _split_by_paragraph(full_text, _DEFAULT_SECTION_MAX)
        chunks = [ParsedChunk(content=sub, chunk_index=i) for i, sub in enumerate(raw_chunks)]

    return ParsedDocument(
        title=meta["title"],
        doc_type=meta["doc_type"],
        content=full_text,
        content_hash=content_hash,
        file_name=file_path.name,
        chunks=chunks,
    )
