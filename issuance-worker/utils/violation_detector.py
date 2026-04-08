import pdfplumber

VIOLATION_RECT_COLOR = (1.0, 1.0, 0.0)


def detect_violation_from_pdf(pdf_path: str) -> bool:
    """
    Input:
        - pdf_path (str): 건축물대장 PDF 파일 경로

    Output:
        - bool: 위반건축물이면 True, 정상이면 False

    Exception:
        - pdfplumber 관련 예외 (호출부에서 처리)

    Description:
        - 건축물대장 PDF 1페이지에서 노란색 rect(non_stroking_color == (1.0, 1.0, 0.0))
          존재 여부로 위반건축물을 판정합니다.
        - 건축HUB 위반건축물 전용 API(getBrViolBldInfo)가 2024.9.2에 폐지되어,
          PDF 시각 요소 기반 감지가 유일한 판별 수단입니다.
    """
    with pdfplumber.open(pdf_path) as pdf:
        if not pdf.pages:
            return False
        page = pdf.pages[0]
        for rect in page.rects:
            if rect.get("non_stroking_color") == VIOLATION_RECT_COLOR:
                return True
    return False
