import pdfplumber


def _is_yellow(color) -> bool:
    """RGB 색상이 노란색 계열인지 tolerance 기반으로 판정합니다."""
    if not isinstance(color, (list, tuple)) or len(color) < 3:
        return False
    r, g, b = color[0], color[1], color[2]
    return r > 0.95 and g > 0.95 and b < 0.1


def detect_violation_from_pdf(pdf_path: str) -> bool:
    """
    Input:
        - pdf_path (str): 건축물대장 PDF 파일 경로

    Output:
        - bool: 위반건축물이면 True, 정상이면 False

    Exception:
        - pdfplumber 관련 예외 (호출부에서 처리)

    Description:
        - 건축물대장 PDF 1페이지에서 노란색 rect 존재 여부로 위반건축물을 판정합니다.
        - non_stroking_color가 (1.0, 1.0, 0.0) 근사값인 rect를 감지합니다.
        - 건축HUB 위반건축물 전용 API(getBrViolBldInfo)가 2024.9.2에 폐지되어,
          PDF 시각 요소 기반 감지가 유일한 판별 수단입니다.
    """
    with pdfplumber.open(pdf_path) as pdf:
        if not pdf.pages:
            return False
        page = pdf.pages[0]
        for rect in page.rects:
            if _is_yellow(rect.get("non_stroking_color")):
                return True
    return False
