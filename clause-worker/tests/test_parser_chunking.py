"""
parser.py 청킹 품질 테스트.

검증 항목:
  1. 토큰 한도 — 법령 800, 판례 섹션별(판결요지 1000 / 이유 900 등) 초과 없음
  2. 빈/파편 chunk — 20토큰 미만 단독 chunk 없음
  3. 메타 prefix — 모든 chunk 첫 줄이 [...]  형식
  4. 하위 계층 prefix — 항·호 분할 chunk에 상위 조문 레이블 포함
  5. 판례 계층 순서 — 'N. 가.' 순서 (역전 없음)
  6. 실제 .doc 파일 — data/ 디렉터리 전체 대상

실행:
  cd clause-worker && uv run pytest tests/test_parser_chunking.py -v
"""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ingestion.parser import (
    _LAW_MAX_TOKENS,
    _SECTION_MAX_TOKENS,
    _DEFAULT_SECTION_MAX,
    clean_text,
    count_tokens,
    parse_document,
    split_law,
    split_precedent,
)

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
_META_RE = re.compile(r'^\[.+\]$')  # chunk 첫 줄이 [...]만으로 이뤄진 한 줄

# ─────────────────────────────────────────────────────────
# 헬퍼
# ─────────────────────────────────────────────────────────

def _max_tok_for_section(section: str) -> int:
    return _SECTION_MAX_TOKENS.get(section, _DEFAULT_SECTION_MAX)


def _assert_chunks_valid(chunks, *, doc_label: str, is_precedent: bool = False):
    """공통 chunk 품질 assertions."""
    assert chunks, f"{doc_label}: chunk가 하나도 없음"

    for i, c in enumerate(chunks):
        text = c.content
        lines = text.splitlines()

        # ── 1. 메타 prefix ──────────────────────────────
        assert _META_RE.match(lines[0]), (
            f"{doc_label} chunk[{i}]: 첫 줄이 메타 prefix가 아님\n>>> {lines[0]!r}"
        )

        # ── 2. 빈/파편 chunk ────────────────────────────
        tok = count_tokens(text)
        assert tok >= 20, (
            f"{doc_label} chunk[{i}]: 너무 짧음 ({tok} tokens)\n>>> {text!r}"
        )

        # ── 3. 토큰 한도 ────────────────────────────────
        if is_precedent:
            # 섹션 이름을 prefix에서 추출해 한도 결정
            m = re.match(r'^\[.+? / (.+?)\]', lines[0])
            section = m.group(1) if m else ""
            limit = _max_tok_for_section(section)
        else:
            limit = _LAW_MAX_TOKENS

        assert tok <= limit, (
            f"{doc_label} chunk[{i}]: 토큰 한도 초과 ({tok} > {limit})\n"
            f"섹션/조: {lines[0]!r}\n내용 앞 100자: {text[:100]!r}"
        )


# ─────────────────────────────────────────────────────────
# 전처리 clean_text
# ─────────────────────────────────────────────────────────

class TestCleanText:

    def test_law_strips_부칙_section(self):
        """법령 부칙 섹션 이후 전체가 제거됨."""
        text = "제1조(목적)\n이 법은 임차인을 보호한다.\n부 칙\n이 법은 공포한 날부터 시행한다."
        result = clean_text("law", text)
        assert "부 칙" not in result
        assert "시행한다" not in result
        assert "제1조" in result

    def test_law_strips_부칙_no_space(self):
        """'부칙' (공백 없음) 형태도 제거됨."""
        text = "제2조(정의)\n본문내용\n부칙\n이 법은 공포한 날부터 시행한다."
        result = clean_text("law", text)
        assert "부칙" not in result
        assert "제2조" in result

    def test_law_no_부칙_unchanged(self):
        """부칙 없는 법령은 원문 그대로."""
        text = "제1조(목적)\n이 법은 임차인을 보호한다."
        assert clean_text("law", text) == text

    def test_precedent_strips_출처_footer(self):
        """판례 (출처 : ...) 푸터가 제거됨."""
        text = "【판결요지】\n임차인을 보호한다.\n(출처 : 대법원 1998. 1. 23. 선고 97다43468 판결 | 사법정보공개포털 판례)"
        result = clean_text("precedent", text)
        assert "(출처" not in result
        assert "판결요지" in result

    def test_enforcement_decree_strips_부칙(self):
        """시행령도 부칙 제거 대상."""
        text = "제1조(목적)\n내용\n부칙\n이 영은 공포한 날부터 시행한다."
        result = clean_text("enforcement_decree", text)
        assert "부칙" not in result


# ─────────────────────────────────────────────────────────
# 합성 텍스트 — 법령
# ─────────────────────────────────────────────────────────

class TestLawChunking:

    def test_short_article_kept_as_one_chunk(self):
        """짧은 조문은 쪼개지 않고 하나의 chunk로 유지."""
        text = (
            "제10조(강행규정)\n"
            "이 법에 위반된 약정으로서 임차인에게 불리한 것은 그 효력이 없다.\n"
        )
        chunks = split_law(text, title="주택임대차보호법")
        assert len(chunks) == 1
        assert "제10조" in chunks[0].content
        assert chunks[0].content.startswith("[주택임대차보호법 제10조(강행규정)]")

    def test_long_article_splits_to_항(self):
        """800토큰 초과 조문은 항 단위로 분할."""
        sentence = "임대차는 그 등기가 없는 경우에도 임차인이 주택의 인도와 주민등록을 마친 때에는 그 다음 날부터 제삼자에 대하여 효력이 생긴다. " * 10
        text = (
            "제3조(대항력 등)\n"
            f"① {sentence}\n"
            f"② {sentence}\n"
            f"③ {sentence}\n"
        )
        chunks = split_law(text, title="주택임대차보호법")
        _assert_chunks_valid(chunks, doc_label="대항력조문(합성)")
        # 항 분할 시 상위 조문 레이블이 모든 chunk에 있어야 함
        for c in chunks:
            assert "제3조" in c.content, f"상위 조문 레이블 누락\n{c.content[:120]}"

    def test_항_with_호_includes_intro(self):
        """호 분할 시 도입문이 모든 chunk에 반복."""
        intro = "다음 각 호의 어느 하나에 해당하는 경우에는 임대차계약을 해지할 수 있다."
        sentence = "임차인이 2기의 차임액에 달하도록 차임을 연체한 사실이 있는 경우를 말한다. " * 15
        text = (
            "제6조의3(계약갱신 거절)\n"
            f"① {intro}\n"
            f"1. {sentence}\n"
            f"2. {sentence}\n"
            f"3. {sentence}\n"
        )
        chunks = split_law(text, title="주택임대차보호법")
        _assert_chunks_valid(chunks, doc_label="호분할(합성)")
        # 호가 분리된 경우 도입문이 각 chunk에 있어야 함
        호_chunks = [c for c in chunks if "제1호" in c.content or "제2호" in c.content or "제3호" in c.content]
        if 호_chunks:
            for c in 호_chunks:
                assert intro[:20] in c.content, (
                    f"호 chunk에 도입문 없음\n{c.content[:200]}"
                )

    def test_no_chunk_exceeds_law_token_limit(self):
        """합성 장문 법령 — 어떤 chunk도 800토큰을 넘지 않음."""
        long_body = "임차인에게 불리한 약정은 효력이 없으며 관련 법령에 따라 처리된다. " * 60
        text = f"제1조(목적)\n{long_body}\n"
        chunks = split_law(text, title="테스트법")
        _assert_chunks_valid(chunks, doc_label="장문법령(합성)")


# ─────────────────────────────────────────────────────────
# 합성 텍스트 — 판례
# ─────────────────────────────────────────────────────────

_CASE_NO = "2012다99999"

# 짧은 판결요지
_SHORT_SUMMARY = "주택임대차보호법에 위반된 약정으로서 임차인에게 불리한 것은 효력이 없다."

# 긴 이유 섹션 — 숫자 항목 + 한글 항목
_LONG_REASON = (
    "원심은 다음과 같이 판단하였다.\n"
    "1. 기초사실\n"
    + ("피고는 2019년 이 사건 건물을 취득하였고 원고와 임대차계약을 체결하였다. " * 12) + "\n"
    "2. 당사자의 주장\n"
    "가. 원고의 주장\n"
    + ("원고는 임차인으로서 계약갱신요구권을 행사하였다고 주장하였다. " * 10) + "\n"
    "나. 피고의 주장\n"
    + ("피고는 자신이 직접 거주할 필요가 있어 갱신을 거절하였다고 주장하였다. " * 10) + "\n"
    "3. 판단\n"
    "가. 관련 법리\n"
    + ("대법원은 임차인 보호 원칙을 일관되게 유지하여 왔다. " * 12) + "\n"
    "나. 이 사건의 적용\n"
    + ("위 법리에 비추어 볼 때 피고의 주장은 이유 없다. " * 12) + "\n"
    "4. 결론\n"
    + ("그러므로 원심판결을 파기하고 사건을 환송한다. " * 8) + "\n"
)


class TestPrecedentChunking:

    def test_short_section_kept_as_one_chunk(self):
        """짧은 판결요지는 쪼개지 않고 하나의 chunk."""
        text = f"【판결요지】\n{_SHORT_SUMMARY}\n"
        chunks = split_precedent(text, case_number=_CASE_NO)
        assert len(chunks) == 1
        assert f"[{_CASE_NO} / 판결요지]" in chunks[0].content

    def test_all_chunks_have_meta_prefix(self):
        """모든 chunk에 사건번호/섹션 메타 prefix."""
        text = (
            f"【판시사항】\n{_SHORT_SUMMARY}\n"
            f"【판결요지】\n{_SHORT_SUMMARY}\n"
            f"【이유】\n{_LONG_REASON}\n"
        )
        chunks = split_precedent(text, case_number=_CASE_NO)
        _assert_chunks_valid(chunks, doc_label="판례(합성)", is_precedent=True)
        for c in chunks:
            assert _CASE_NO in c.content, (
                f"사건번호 없음\n{c.content[:120]}"
            )

    def test_no_chunk_exceeds_section_token_limit(self):
        """모든 chunk가 섹션별 토큰 한도 이하."""
        text = (
            f"【판결요지】\n{_SHORT_SUMMARY}\n"
            f"【이유】\n{_LONG_REASON}\n"
        )
        chunks = split_precedent(text, case_number=_CASE_NO)
        _assert_chunks_valid(chunks, doc_label="판례토큰한도(합성)", is_precedent=True)

    def test_letter_item_order_not_reversed(self):
        """가./나. 항목 앞에 상위 숫자 번호가 올바른 순서로 붙음 (역전 없음)."""
        text = f"【이유】\n{_LONG_REASON}\n"
        chunks = split_precedent(text, case_number=_CASE_NO)

        for c in chunks:
            lines = c.content.splitlines()
            for line in lines:
                # '가. 1.' 또는 '나. 2.' 형태면 역전 — 숫자가 한글 뒤에 오면 안 됨
                assert not re.match(r'^[가-힣]\.\s+\d+\.', line), (
                    f"계층 순서 역전 감지\n>>> {line!r}\n\nchunk:\n{c.content[:300]}"
                )

    def test_number_item_has_parent_context(self):
        """숫자 항목 분할 시 상위 서두가 첫 번째 chunk에 포함."""
        intro = "원심은 다음과 같이 판단하였다."
        sentence = "임차인이 적법하게 계약갱신요구권을 행사하였다. " * 20
        text = f"【이유】\n{intro}\n1. 기초사실\n{sentence}\n2. 판단\n{sentence}\n"
        chunks = split_precedent(text, case_number=_CASE_NO)
        first_chunk = chunks[0].content if chunks else ""
        assert intro[:15] in first_chunk, (
            f"숫자항목 서두가 첫 chunk에 없음\n{first_chunk[:200]}"
        )

    def test_single_long_line_does_not_exceed_limit(self):
        """단일 줄이 토큰 한도를 초과해도 강제 절단 후 반환."""
        long_line = "임차인에게불리한약정은효력이없다" * 200  # 줄바꿈 없는 초장문
        text = f"【이유】\n{long_line}\n"
        chunks = split_precedent(text, case_number=_CASE_NO)
        assert chunks, "chunk 생성 실패"
        for c in chunks:
            section = "이유"
            limit = _max_tok_for_section(section)
            tok = count_tokens(c.content)
            assert tok <= limit, f"강제절단 후에도 {tok} > {limit}"

    def test_skipped_sections_not_in_output(self):
        """원고/피고/원심판결/전문 섹션은 chunk에 포함되지 않음."""
        text = (
            "【원고】 홍길동\n"
            "【피고】 임꺽정\n"
            "【원심판결】 서울고등법원 2020나12345\n"
            f"【판결요지】\n{_SHORT_SUMMARY}\n"
        )
        chunks = split_precedent(text, case_number=_CASE_NO)
        for c in chunks:
            for skip in ("원고", "피고", "원심판결"):
                assert f"/ {skip}]" not in c.content, (
                    f"스킵 대상 섹션이 chunk에 포함됨: {skip}"
                )


# ─────────────────────────────────────────────────────────
# 실제 .doc 파일
# ─────────────────────────────────────────────────────────

def _collect_doc_files():
    if not DATA_DIR.exists():
        return []
    return list(DATA_DIR.glob("*.doc"))


@pytest.mark.skipif(not DATA_DIR.exists(), reason="data/ 디렉터리 없음")
class TestRealDocFiles:

    @pytest.mark.parametrize("doc_path", _collect_doc_files(), ids=lambda p: p.stem)
    def test_parse_and_validate(self, doc_path: Path):
        """실제 .doc 파일 파싱 후 모든 품질 기준 충족."""
        doc = parse_document(doc_path)
        assert doc.chunks, f"{doc_path.stem}: chunk 없음"

        is_prec = doc.doc_type == "precedent"
        _assert_chunks_valid(doc.chunks, doc_label=doc_path.stem, is_precedent=is_prec)

    @pytest.mark.parametrize("doc_path", [p for p in _collect_doc_files() if "판례" in p.stem],
                             ids=lambda p: p.stem)
    def test_precedent_letter_order(self, doc_path: Path):
        """판례 파일 — 가./나. 역전 없음."""
        doc = parse_document(doc_path)
        for c in doc.chunks:
            for line in c.content.splitlines():
                assert not re.match(r'^[가-힣]\.\s+\d+\.', line), (
                    f"{doc_path.stem}: 계층 순서 역전\n>>> {line!r}"
                )

    @pytest.mark.parametrize("doc_path", [p for p in _collect_doc_files() if "판례" in p.stem],
                             ids=lambda p: p.stem)
    def test_precedent_all_chunks_have_case_number(self, doc_path: Path):
        """판례 chunk — 사건번호가 모든 chunk에 포함."""
        doc = parse_document(doc_path)
        case_no = doc.title
        for i, c in enumerate(doc.chunks):
            assert case_no in c.content, (
                f"{doc_path.stem} chunk[{i}]: 사건번호 '{case_no}' 없음\n"
                f"첫 줄: {c.content.splitlines()[0]!r}"
            )

    @pytest.mark.parametrize("doc_path", [p for p in _collect_doc_files() if "판례" not in p.stem],
                             ids=lambda p: p.stem)
    def test_law_chunks_have_article_label(self, doc_path: Path):
        """법령 chunk — 조문 번호가 모든 chunk에 포함."""
        doc = parse_document(doc_path)
        for i, c in enumerate(doc.chunks):
            assert re.search(r'제\d+조', c.content), (
                f"{doc_path.stem} chunk[{i}]: 조문 번호 없음\n"
                f"첫 줄: {c.content.splitlines()[0]!r}"
            )
