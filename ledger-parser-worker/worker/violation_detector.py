import pdfplumber


def _is_yellow(color) -> bool:
    """RGB 색상이 노란색 계열인지 tolerance 기반으로 판정합니다."""
    if not isinstance(color, (list, tuple)) or len(color) < 3:
        return False
    r, g, b = color[0], color[1], color[2]
    return r > 0.95 and g > 0.95 and b < 0.1


def detect_violation_from_pdf(pdf_path: str) -> bool:
    """
    건축물대장 PDF 1페이지에서 노란색 rect 존재 여부로 위반건축물을 판정합니다.
    """
    with pdfplumber.open(pdf_path) as pdf:
        if not pdf.pages:
            return False
        page = pdf.pages[0]
        for rect in page.rects:
            if _is_yellow(rect.get("non_stroking_color")):
                return True
    return False
