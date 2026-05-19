"""세움터(eais.go.kr) 건축물대장 자동 발급 봇.

세움터 사이트에서 주소를 입력하여 건축물대장 PDF를 자동으로 발급한다.

환경변수:
    EAIS_ID: 세움터 로그인 아이디
    EAIS_PASSWORD: 세움터 로그인 비밀번호

실행 흐름 (11단계):
    1. 세움터 메인 접속
    2. 인증 페이지 직접 이동 (Nuxt SPA 우회)
    3. 정부 SSO '로그인 하기' 클릭
    4. '아이디 로그인' 선택
    5. ID/PW 입력 및 로그인 (Vue.js v-model 반응성 트리거)
    6. 건축물대장 발급 페이지 직접 이동
    7. 도로명주소 팝업 열기 → 주소 검색
    8. 주소 선택 버튼 클릭
    9. 건축물대장 종류 탭 선택 → ag-grid 체크박스 → 담기
    10. 발급 신청 → 확인 → 신청내역 페이지 이동
    11. 신청내역에서 '발급' 링크 클릭 → ClipReport pdfDownLoad() 호출 → PDF 저장
"""

import glob
import logging
import os
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass

from selenium import webdriver
from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from webdriver_manager.chrome import ChromeDriverManager

# 이관 출처: doongzi-backend/app/domains/checklist/utils/building_ledger/building_ledger_issuance.py
# 원본 import: from app.core.config import get_settings
from worker.config import get_settings


@dataclass(frozen=True)
class LedgerIssueResult:
    pdf_path: str
    ledger_type: str | None
    selected_tab_name: str | None
    selected_reason: str
    selected_row_text: str | None = None
    fallback_from: str | None = None
    fallback_reason: str | None = None


@dataclass(frozen=True)
class LedgerRowCandidate:
    row_index: str
    row_text: str
    dong_text: str | None = None
    ho_text: str | None = None


class BuildingLedgerBot:
    """세움터 건축물대장 자동 발급 봇."""

    # URL 상수
    EAIS_URL = "https://www.eais.go.kr/"
    AUTH_URL = "https://www.eais.go.kr/moct/bci/aza01/BCIAZA01F02?returnUrl=%2Fbci%2FBCIAAA02L01"
    LEDGER_URL = "https://www.eais.go.kr/moct/bci/aaa02/BCIAAA02L01"

    # Sleep 시간 상수 (초)
    SLEEP_INPUT = 0.3  # 입력 필드 조작 후 대기
    SLEEP_CLICK = 1  # 클릭 후 대기
    SLEEP_PAGE_LOAD = 3  # 페이지 초기 로딩 대기
    SLEEP_PAGE_TRANSITION = 4  # 페이지 전환 후 대기

    LEDGER_TAB_EXCLUSIVE = "전유부"
    LEDGER_TAB_FALLBACK_AFTER_EXCLUSIVE = (
        "표제부",
        "다가구",
        "일반건축물",
        "총괄표제부",
        "임대형기숙사",
    )
    LEDGER_TAB_FALLBACK_WITHOUT_EXCLUSIVE = (
        "다가구",
        "일반건축물",
        "표제부",
        "총괄표제부",
        "임대형기숙사",
    )
    LEDGER_TYPE_BY_TAB_NAME = {
        LEDGER_TAB_EXCLUSIVE: "EXCLUSIVE",
        "표제부": "TITLE",
        "일반건축물": "GENERAL",
        "다가구": "MULTI_FAMILY",
        "총괄표제부": "SUMMARY_TITLE",
        "임대형기숙사": "DORMITORY",
    }

    def __init__(self, headless: bool = True, pdf_dir: str | None = None) -> None:
        """봇을 초기화한다.

        Input:
            headless (bool): 브라우저 헤드리스 모드 여부 (기본값: True, 개발 중 화면 확인용)
            pdf_dir (str | None): PDF 저장 디렉토리 (기본값: None → ~/Downloads)

        Output:
            None

        Exception:
            WebDriverException: ChromeDriver 설치/실행에 실패한 경우 발생

        Description:
            - 세션별 디버그 출력 디렉토리와 로거를 생성한다.
            - ChromeDriver를 자동 설치하고 브라우저를 실행한다.
            - 현재 코드 스냅샷을 세션 디렉토리에 복사한다.
        """
        self.pdf_path: str | None = None
        self._reset_selection_state()
        self.pdf_dir = (
            os.path.abspath(pdf_dir)
            if pdf_dir
            else os.path.join(os.path.expanduser("~"), "Downloads")
        )
        self.timestamp = time.strftime("%Y%m%d_%H%M%S")
        self.session_dir = os.path.join(
            os.path.expanduser("~"),
            "doongzi_debug_outputs",
            f"building_ledger_{self.timestamp}",
        )
        os.makedirs(self.session_dir, exist_ok=True)

        # 로거 설정
        self.logger = logging.getLogger(f"BuildingLedgerBot_{self.timestamp}")
        self.logger.setLevel(logging.INFO)

        # 파일 핸들러 - 세션별 로그 파일
        log_file = os.path.join(self.session_dir, "automation.log")
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.INFO)

        # 콘솔 핸들러
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)

        # 포맷 설정
        formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        file_handler.setFormatter(formatter)
        console_handler.setFormatter(formatter)
        self.logger.addHandler(file_handler)
        self.logger.addHandler(console_handler)

        self.logger.info("세션 시작: %s", self.session_dir)
        shutil.copy(__file__, os.path.join(self.session_dir, "code_snapshot.py"))

        options = Options()
        if headless:
            options.add_argument("--headless=new")
        profile_dir = os.getenv(
            "CHROME_PROFILE_DIR",
            os.path.abspath(
                os.path.join(os.path.dirname(__file__), "..", "..", "chrome-profile")
            ),
        )
        os.makedirs(profile_dir, mode=0o700, exist_ok=True)
        options.add_argument(f"--user-data-dir={profile_dir}")
        self.logger.info("Chrome profile dir: %s", profile_dir)
        options.add_argument("--window-size=1920,1080")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        chrome_bin = os.getenv("CHROME_BIN")
        if chrome_bin:
            options.binary_location = chrome_bin
        os.makedirs(self.pdf_dir, exist_ok=True)

        chromedriver_path = os.getenv("CHROMEDRIVER_PATH")
        service = (
            Service(chromedriver_path)
            if chromedriver_path
            else Service(ChromeDriverManager().install())
        )
        self.driver = webdriver.Chrome(service=service, options=options)
        self.wait = WebDriverWait(self.driver, 20)

    def _reset_selection_state(self) -> None:
        self.selected_tab_name: str | None = None
        self.selected_reason: str | None = None
        self.selected_row_text: str | None = None
        self.selected_ledger_type: str | None = None
        self.fallback_from: str | None = None
        self.fallback_reason: str | None = None

    def _ledger_type_for_tab_name(self, tab_name: str | None) -> str | None:
        if tab_name is None:
            return None
        return self.LEDGER_TYPE_BY_TAB_NAME.get(tab_name)

    def _record_ledger_selection(
        self,
        tab: dict[str, object],
        *,
        reason: str,
    ) -> None:
        tab_name = str(tab.get("name") or "")
        self.selected_tab_name = tab_name or None
        self.selected_reason = reason
        self.selected_ledger_type = self._ledger_type_for_tab_name(
            self.selected_tab_name
        )

    def save_screenshot(self, step_name: str) -> None:
        """현재 페이지 스크린샷(PNG)을 저장한다.

        Input:
            step_name (str): 파일명에 사용할 단계 이름

        Output:
            None

        Exception:
            없음

        Description:
            - {session_dir}/{step_name}.png로 저장한다.
            - 민감 입력값 노출을 막기 위해 HTML page_source는 저장하지 않는다.
        """
        base = os.path.join(self.session_dir, step_name)
        self.driver.save_screenshot(f"{base}.png")
        self.logger.info("스크린샷 저장: %s", step_name)

    @staticmethod
    def _parse_tab_count(tab_text: str) -> int:
        nums = re.findall(r"\d+", tab_text)
        return int(nums[-1]) if nums else 0

    @staticmethod
    def _build_address_search_keyword(address: str) -> str:
        base_address = address.split(",", 1)[0].strip()
        parts = base_address.split()
        sido_suffixes = ("특별시", "광역시", "특별자치시", "특별자치도", "도")
        if len(parts) >= 3 and parts[0].endswith(sido_suffixes):
            return " ".join(parts[1:])
        return base_address

    @staticmethod
    def _canonicalize_ho_for_match(value: str | None) -> str | None:
        if not value:
            return None
        normalized = re.sub(r"\s+", "", value).upper()
        normalized = re.sub(r"^(제)", "", normalized)
        normalized = re.sub(r"(호)$", "", normalized)
        # 세움터 row 비교 전용 canonical 값이다. 저장값이나 등기부 검색어로 쓰지 않는다.
        normalized = re.sub(r"^(지하|비|B)(?=\d)", "B", normalized)

        if normalized.isdigit():
            return str(int(normalized))

        prefixed_number = re.fullmatch(r"([A-Z가-힣]+)(0*\d+)", normalized)
        if prefixed_number:
            return f"{prefixed_number.group(1)}{int(prefixed_number.group(2))}"

        return normalized

    @classmethod
    def _extract_target_ho(cls, address_detail: str | None) -> str | None:
        if not address_detail:
            return None

        detail = address_detail.strip().upper()
        basement_ho_match = re.search(
            r"(?:^|[^A-Z가-힣0-9])(?:제\s*)?(지하|비|B)\s*(\d{1,5})\s*호",
            detail,
        )
        if basement_ho_match:
            return f"B{int(basement_ho_match.group(2))}"

        ho_candidates = re.findall(
            r"(?:^|[^A-Z가-힣0-9])(?:제\s*)?"
            r"([A-Z가-힣]?\s*\d{1,5}[A-Z가-힣]?)\s*호",
            detail,
        )
        if ho_candidates:
            return cls._canonicalize_ho_for_match(ho_candidates[-1])

        detail_without_floor = re.sub(
            r"(?:지하|B)?\s*(?:제\s*)?\d+\s*층",
            " ",
            detail,
        )
        number_candidates = re.findall(r"[A-Z가-힣]?\s*\d{1,5}[A-Z가-힣]?", detail_without_floor)
        if number_candidates:
            return cls._canonicalize_ho_for_match(number_candidates[-1])
        return None

    @staticmethod
    def _normalize_dong(value: str | None) -> str | None:
        if not value:
            return None
        normalized = re.sub(r"\s+", "", value).upper()
        normalized = re.sub(r"^제", "", normalized)
        normalized = re.sub(r"동$", "", normalized)
        if normalized.isdigit():
            return str(int(normalized))
        return normalized or None

    @classmethod
    def _extract_target_dong(cls, address_detail: str | None) -> str | None:
        if not address_detail:
            return None

        detail = address_detail.strip().upper()
        dong_candidates = re.findall(
            r"(?:^|[^A-Z가-힣0-9])(?:제\s*)?"
            r"([A-Z가-힣0-9][A-Z가-힣0-9-]{0,15})\s*동"
            r"(?=\s*(?:(?:B\s*\d+|지하\s*\d+|\d+)\s*층|[A-Z0-9-]+\s*호)"
            r"|$|[^A-Z가-힣0-9])",
            detail,
        )
        if dong_candidates:
            return cls._normalize_dong(dong_candidates[-1])
        return None

    def _get_active_ledger_tab_body(self) -> WebElement:
        return self.wait.until(
            EC.presence_of_element_located(
                (
                    By.XPATH,
                    "//div[contains(@class,'compSelTblBody')"
                    " and not(contains(@style,'display:none'))"
                    " and not(contains(@style,'display: none'))]",
                )
            )
        )

    def _collect_ledger_tabs(self) -> list[dict[str, object]]:
        tab_items = self.driver.find_elements(
            By.XPATH, "//ul[contains(@class,'complaintSelTab')]//li"
        )
        tabs: list[dict[str, object]] = []
        for index, tab in enumerate(tab_items):
            text = tab.text.strip()
            try:
                name = tab.find_element(By.CSS_SELECTOR, "p").text.strip()
            except NoSuchElementException:
                name = re.sub(r"\d+", "", text).strip()

            try:
                count_text = tab.find_element(By.CSS_SELECTOR, "em").text
                count = int(re.sub(r"\D+", "", count_text) or "0")
            except NoSuchElementException:
                count = self._parse_tab_count(text)

            tabs.append(
                {
                    "index": index,
                    "name": name,
                    "count": count,
                    "text": text,
                    "element": tab,
                }
            )
        return tabs

    @staticmethod
    def _find_first_available_tab(
        tabs: list[dict[str, object]], names: tuple[str, ...]
    ) -> dict[str, object] | None:
        for name in names:
            for tab in tabs:
                if tab["name"] == name and int(tab["count"]) > 0:
                    return tab
        return None

    def _click_ledger_tab(self, tab: dict[str, object], reason: str) -> None:
        element = tab["element"]
        if not isinstance(element, WebElement):
            raise RuntimeError("Ledger tab element is not a WebElement")

        self._record_ledger_selection(tab, reason=reason)
        self.driver.execute_script(
            "arguments[0].scrollIntoView({block:'center'});", element
        )
        time.sleep(0.3)
        ActionChains(self.driver).move_to_element(element).click().perform()
        self.logger.info(
            "ledger tab selected: name=%s count=%s reason=%s text=%s",
            tab["name"],
            tab["count"],
            reason,
            str(tab["text"])[:80],
        )

    def _collect_rendered_exclusive_row_candidates(
        self, active_tab_body: WebElement
    ) -> list[LedgerRowCandidate]:
        rows = active_tab_body.find_elements(
            By.CSS_SELECTOR, ".ag-center-cols-container .ag-row[role='row']"
        )
        candidates: list[LedgerRowCandidate] = []

        for row in rows:
            row_index = row.get_attribute("row-index")
            if row_index is None:
                continue

            row_text = row.text.strip()
            try:
                ho_text = row.find_element(By.CSS_SELECTOR, ".ag-cell[col-id='hoNm']").text
            except NoSuchElementException:
                ho_text = None

            try:
                dong_text = row.find_element(
                    By.CSS_SELECTOR, ".ag-cell[col-id='dongNm']"
                ).text
            except NoSuchElementException:
                dong_text = None

            candidates.append(
                LedgerRowCandidate(
                    row_index=row_index,
                    row_text=row_text,
                    dong_text=dong_text.strip() if dong_text else None,
                    ho_text=ho_text.strip() if ho_text else None,
                )
            )

        return candidates

    def _select_exclusive_row_candidate(
        self,
        candidates_by_index: dict[str, LedgerRowCandidate],
        target_ho: str,
        target_dong: str | None,
    ) -> tuple[LedgerRowCandidate | None, str | None]:
        ho_matches = [
            candidate
            for candidate in candidates_by_index.values()
            if self._canonicalize_ho_for_match(candidate.ho_text) == target_ho
        ]
        if not ho_matches:
            return None, None

        if target_dong:
            dong_ho_matches = [
                candidate
                for candidate in ho_matches
                if self._matches_dong(candidate, target_dong)
            ]
            if len(dong_ho_matches) == 1:
                return dong_ho_matches[0], "exclusive_dong_ho_exact_match"
            if len(dong_ho_matches) > 1:
                self.logger.warning(
                    "전유부 row 선택 실패: dong=%s ho=%s 매칭 row-index가 %s입니다.",
                    target_dong,
                    target_ho,
                    sorted(candidate.row_index for candidate in dong_ho_matches),
                )
                return None, None

            self.logger.info(
                "전유부 동+호 매칭 실패: target_dong=%s target_ho=%s ho_matches=%d",
                target_dong,
                target_ho,
                len(ho_matches),
            )
            return None, None

        if len(ho_matches) == 1:
            return ho_matches[0], "exclusive_ho_exact_match"

        self.logger.warning(
            "전유부 row 선택 실패: hoNm=%s 매칭 row-index가 %s입니다.",
            target_ho,
            sorted(candidate.row_index for candidate in ho_matches),
        )
        return None, None

    def _select_exclusive_row_by_address_detail(
        self, address_detail: str | None
    ) -> bool:
        target_ho = self._extract_target_ho(address_detail)
        if not target_ho:
            self.logger.info("전유부 row 선택 생략: address_detail에서 호수를 추출할 수 없음")
            return False

        target_dong = self._extract_target_dong(address_detail)
        active_tab_body = self._get_active_ledger_tab_body()
        try:
            viewport = active_tab_body.find_element(By.CSS_SELECTOR, ".ag-body-viewport")
        except NoSuchElementException:
            self.logger.warning("전유부 row 선택 실패: ag-grid viewport를 찾을 수 없음")
            return False

        self.driver.execute_script("arguments[0].scrollTop = 0;", viewport)
        time.sleep(self.SLEEP_INPUT)
        candidates_by_index: dict[str, LedgerRowCandidate] = {}

        for attempt in range(100):
            for candidate in self._collect_rendered_exclusive_row_candidates(
                active_tab_body
            ):
                candidates_by_index.setdefault(candidate.row_index, candidate)

            rendered_hos = [
                normalized_ho
                for candidate in candidates_by_index.values()
                if (normalized_ho := self._canonicalize_ho_for_match(candidate.ho_text))
            ]
            scroll_top = int(
                self.driver.execute_script(
                    "return Math.round(arguments[0].scrollTop || 0);", viewport
                )
                or 0
            )
            self.logger.info(
                "전유부 row 탐색: target_dong=%s target_ho=%s attempt=%d "
                "scrollTop=%d collected=%d rendered_hos=%s",
                target_dong,
                target_ho,
                attempt + 1,
                scroll_top,
                len(candidates_by_index),
                ", ".join(rendered_hos[:3] + ["..."] + rendered_hos[-3:])
                if len(rendered_hos) > 6
                else ", ".join(rendered_hos),
            )

            scroll_height = int(
                self.driver.execute_script("return arguments[0].scrollHeight || 0;", viewport)
                or 0
            )
            client_height = int(
                self.driver.execute_script("return arguments[0].clientHeight || 0;", viewport)
                or 0
            )
            max_scroll_top = max(scroll_height - client_height, 0)
            if scroll_top >= max_scroll_top - 2:
                break

            next_scroll_top = min(
                scroll_top + max(int(client_height * 0.8), 42),
                max_scroll_top,
            )
            self.driver.execute_script(
                "arguments[0].scrollTop = arguments[1];",
                viewport,
                next_scroll_top,
            )
            time.sleep(self.SLEEP_INPUT)

        selected_candidate, selected_reason = self._select_exclusive_row_candidate(
            candidates_by_index,
            target_ho,
            target_dong,
        )
        if selected_candidate:
            clicked = self._click_exclusive_row_by_index(
                active_tab_body,
                viewport,
                target_ho,
                selected_candidate.row_index,
            )
            if clicked:
                self.selected_reason = selected_reason
            return clicked

        self.logger.info("전유부 row 선택 실패: hoNm=%s를 찾지 못함", target_ho)
        return False

    def _click_exclusive_row_by_index(
        self,
        active_tab_body: WebElement,
        viewport: WebElement,
        target_ho: str,
        row_index: str,
    ) -> bool:
        scroll_top = max(int(row_index) * 42, 0)
        self.driver.execute_script("arguments[0].scrollTop = arguments[1];", viewport, scroll_top)
        time.sleep(self.SLEEP_CLICK)

        for _ in range(10):
            rows = active_tab_body.find_elements(
                By.CSS_SELECTOR,
                f".ag-center-cols-container .ag-row[row-index='{row_index}']",
            )
            for row in rows:
                try:
                    ho_text = row.find_element(By.CSS_SELECTOR, ".ag-cell[col-id='hoNm']").text
                except NoSuchElementException:
                    continue
                if self._canonicalize_ho_for_match(ho_text) != target_ho:
                    continue

                checkbox = row.find_element(
                    By.CSS_SELECTOR, ".ag-cell[col-id='0'] .ag-checkbox-input-wrapper"
                )
                self.driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center',inline:'center'});",
                    checkbox,
                )
                time.sleep(self.SLEEP_INPUT)
                ActionChains(self.driver).move_to_element(checkbox).click().perform()
                self.selected_row_text = row.text.strip()
                self.logger.info(
                    "전유부 row 선택 완료: hoNm=%s row_index=%s",
                    target_ho,
                    row_index,
                )
                return True
            time.sleep(self.SLEEP_INPUT)

        self.logger.info(
            "전유부 row 선택 실패: row-index=%s 재렌더링 후 체크박스를 찾지 못함",
            row_index,
        )
        return False

    def _collect_rendered_row_candidates(
        self, active_tab_body: WebElement
    ) -> list[LedgerRowCandidate]:
        rows = active_tab_body.find_elements(
            By.CSS_SELECTOR, ".ag-center-cols-container .ag-row[role='row']"
        )
        candidates: list[LedgerRowCandidate] = []
        for row in rows:
            row_index = row.get_attribute("row-index")
            if row_index is None:
                continue

            row_text = row.text.strip()
            try:
                dong_text = row.find_element(
                    By.CSS_SELECTOR, ".ag-cell[col-id='dongNm']"
                ).text
            except NoSuchElementException:
                dong_text = None

            candidates.append(
                LedgerRowCandidate(
                    row_index=row_index,
                    row_text=row_text,
                    dong_text=dong_text.strip() if dong_text else None,
                )
            )
        return candidates

    def _collect_fallback_row_candidates(
        self, active_tab_body: WebElement, viewport: WebElement
    ) -> list[LedgerRowCandidate]:
        self.driver.execute_script("arguments[0].scrollTop = 0;", viewport)
        time.sleep(self.SLEEP_INPUT)

        candidates_by_index: dict[str, LedgerRowCandidate] = {}
        for attempt in range(100):
            for candidate in self._collect_rendered_row_candidates(active_tab_body):
                candidates_by_index.setdefault(candidate.row_index, candidate)

            scroll_top = int(
                self.driver.execute_script(
                    "return Math.round(arguments[0].scrollTop || 0);", viewport
                )
                or 0
            )
            scroll_height = (
                int(
                    self.driver.execute_script(
                        "return arguments[0].scrollHeight || 0;", viewport
                    )
                    or 0
                )
            )
            client_height = (
                int(
                    self.driver.execute_script(
                        "return arguments[0].clientHeight || 0;", viewport
                    )
                    or 0
                )
            )
            max_scroll_top = max(scroll_height - client_height, 0)

            self.logger.info(
                "fallback row 수집: attempt=%d scrollTop=%d collected=%d",
                attempt + 1,
                scroll_top,
                len(candidates_by_index),
            )
            if scroll_top >= max_scroll_top - 2:
                break

            next_scroll_top = min(
                scroll_top + max(int(client_height * 0.8), 42),
                max_scroll_top,
            )
            self.driver.execute_script(
                "arguments[0].scrollTop = arguments[1];",
                viewport,
                next_scroll_top,
            )
            time.sleep(self.SLEEP_INPUT)

        return sorted(
            candidates_by_index.values(),
            key=lambda item: int(item.row_index),
        )

    def _matches_dong(self, candidate: LedgerRowCandidate, target_dong: str) -> bool:
        normalized_dong = self._normalize_dong(candidate.dong_text)
        if normalized_dong == target_dong:
            return True

        row_text = candidate.row_text.upper()
        dong_pattern = (
            rf"(?:^|[^A-Z가-힣0-9])"
            rf"(?:제\s*)?{re.escape(target_dong)}\s*동"
            rf"(?:$|[^A-Z가-힣0-9])"
        )
        return re.search(dong_pattern, row_text) is not None

    def _click_row_candidate(
        self,
        active_tab_body: WebElement,
        viewport: WebElement,
        candidate: LedgerRowCandidate,
    ) -> bool:
        scroll_top = max(int(candidate.row_index) * 42, 0)
        self.driver.execute_script(
            "arguments[0].scrollTop = arguments[1];", viewport, scroll_top
        )
        time.sleep(self.SLEEP_CLICK)

        for _ in range(10):
            rows = active_tab_body.find_elements(
                By.CSS_SELECTOR,
                f".ag-center-cols-container .ag-row[row-index='{candidate.row_index}']",
            )
            for row in rows:
                checkbox = row.find_element(
                    By.CSS_SELECTOR, ".ag-checkbox-input-wrapper"
                )
                self.driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center',inline:'center'});",
                    checkbox,
                )
                time.sleep(self.SLEEP_INPUT)
                ActionChains(self.driver).move_to_element(checkbox).click().perform()
                self.selected_row_text = row.text.strip() or candidate.row_text
                return True
            time.sleep(self.SLEEP_INPUT)

        return False

    def _select_fallback_row_by_address_detail(
        self, address_detail: str | None
    ) -> bool:
        active_tab_body = self._get_active_ledger_tab_body()
        try:
            viewport = active_tab_body.find_element(By.CSS_SELECTOR, ".ag-body-viewport")
        except NoSuchElementException:
            self.logger.warning("fallback row 선택 실패: ag-grid viewport를 찾을 수 없음")
            return False

        candidates = self._collect_fallback_row_candidates(active_tab_body, viewport)
        if not candidates:
            self.logger.warning("fallback row 선택 실패: 선택 가능한 row가 없음")
            return False

        selected_candidate = candidates[0]
        target_dong = self._extract_target_dong(address_detail)
        if len(candidates) == 1:
            self.selected_reason = "fallback_single_row"
        elif target_dong:
            dong_matches = [
                candidate
                for candidate in candidates
                if self._matches_dong(candidate, target_dong)
            ]
            if len(dong_matches) == 1:
                selected_candidate = dong_matches[0]
                self.selected_reason = "fallback_dong_match"
            else:
                self.selected_reason = "fallback_first_row_without_dong_match"
                self.logger.info(
                    "fallback 동 매칭 실패 또는 복수: target_dong=%s matches=%d",
                    target_dong,
                    len(dong_matches),
                )
        else:
            self.selected_reason = "fallback_first_row_without_dong_match"

        clicked = self._click_row_candidate(active_tab_body, viewport, selected_candidate)
        if clicked:
            self.logger.info(
                "fallback row 선택 완료: row_index=%s reason=%s row_text=%s",
                selected_candidate.row_index,
                self.selected_reason,
                (self.selected_row_text or selected_candidate.row_text)[:100],
            )
        return clicked

    def log_browser_context(self, label: str) -> None:
        """현재 브라우저 실행 환경을 로그로 남긴다."""
        try:
            user_agent = self.driver.execute_script("return navigator.userAgent")
            platform = self.driver.execute_script("return navigator.platform")
            webdriver_flag = self.driver.execute_script("return navigator.webdriver")
            self.logger.info(
                "[%s] browser_context url=%s | ua=%s | platform=%s | webdriver=%s",
                label,
                self.driver.current_url,
                user_agent,
                platform,
                webdriver_flag,
            )
        except Exception as exc:
            self.logger.warning("[%s] browser_context logging failed: %s", label, exc)

    def clear_pending_ledger_complaints(self) -> None:
        """발급 페이지 우측 '신청할 민원' 목록에 남은 이전 민원을 모두 삭제한다."""
        delete_button_selector = ".complaintList button.btnDel"
        total_selector = ".complaintOrder .total em"

        try:
            WebDriverWait(self.driver, 10).until(
                EC.presence_of_element_located((By.CSS_SELECTOR, ".complaintOrder"))
            )
        except TimeoutException:
            raise RuntimeError("신청할 민원 영역을 확인하지 못했습니다.")

        removed_count = 0
        for _ in range(10):
            delete_buttons = self.driver.find_elements(
                By.CSS_SELECTOR, delete_button_selector
            )
            if not delete_buttons:
                break

            before_count = len(delete_buttons)
            try:
                delete_btn = delete_buttons[0]
                item_text = delete_btn.find_element(By.XPATH, "..").text.strip()
                self.logger.info("남은 신청 민원 삭제: %s", item_text[:100])
                self.driver.execute_script(
                    "arguments[0].scrollIntoView({block:'center'});", delete_btn
                )
                self.driver.execute_script("arguments[0].click();", delete_btn)
                removed_count += 1
            except StaleElementReferenceException:
                continue

            try:
                WebDriverWait(self.driver, 5).until(
                    lambda d: len(
                        d.find_elements(By.CSS_SELECTOR, delete_button_selector)
                    )
                    < before_count
                )
            except TimeoutException:
                self.logger.warning("신청 민원 삭제 반영 대기 타임아웃 - 계속 진행")
            time.sleep(self.SLEEP_INPUT)

        remaining_buttons = self.driver.find_elements(
            By.CSS_SELECTOR, delete_button_selector
        )
        total_el = self.driver.find_elements(By.CSS_SELECTOR, total_selector)
        total_text = total_el[0].text.strip() if total_el else "unknown"
        self.logger.info(
            "신청할 민원 정리 완료: removed=%d, remaining_buttons=%d, total=%s",
            removed_count,
            len(remaining_buttons),
            total_text,
        )

        if remaining_buttons:
            raise RuntimeError("이전 신청 민원을 모두 삭제하지 못했습니다.")
        total_nums = re.findall(r"\d+", total_text)
        if total_nums and int(total_nums[0]) > 0:
            raise RuntimeError("신청할 민원 총 건수가 0이 아닙니다.")

    def run_step(
        self,
        step_num: int,
        step_name: str,
        action_fn: Callable[[], None],
        verify_fn: Callable[[], bool] | None = None,
        verify_msg: str = "",
    ) -> bool:
        """자동화 단계를 실행하고 결과를 검증한다.

        Input:
            step_num (int): 단계 번호
            step_name (str): 단계 이름 (스크린샷 파일명에 사용)
            action_fn (Callable[[], None]): 실행할 동작 함수
            verify_fn (Callable[[], bool] | None): 검증 함수 (None이면 생략)
            verify_msg (str): 검증 성공/실패 시 출력할 메시지

        Output:
            bool: 단계 성공 여부

        Exception:
            없음 (내부에서 모두 처리)

        Description:
            - action_fn 실행 후 예외 발생 시 실패 스크린샷을 저장하고 False를 반환한다.
            - verify_fn이 있으면 추가 검증을 수행한다.
            - 성공/실패 여부와 관계없이 스크린샷을 저장한다.
        """
        self.logger.info("=== Step %d 시작: %s ===", step_num, step_name)
        try:
            action_fn()
        except Exception as e:
            self.logger.error(
                "Step %d 예외[%s]: %s - %s", step_num, type(e).__name__, step_name, e
            )
            self.save_screenshot(f"FAIL_step{step_num}_{step_name}")
            return False

        if verify_fn and not verify_fn():
            self.logger.error("Step %d 검증 실패: %s", step_num, verify_msg)
            self.save_screenshot(f"FAIL_step{step_num}_{step_name}")
            return False

        self.logger.info("Step %d 완료: %s", step_num, step_name)
        self.save_screenshot(f"step{step_num}_{step_name}")
        return True

    def run(
        self, address: str, address_detail: str | None = None
    ) -> LedgerIssueResult | None:
        """세움터에서 건축물대장를 발급하고 PDF 경로를 반환한다.

        Input:
            address (str): 발급할 건물 주소

        Output:
            str | None: 다운로드된 PDF 파일 절대 경로, 실패 또는 미확인 시 None

        Exception:
            없음 (내부에서 모두 처리)

        Description:
            - 세움터 접속 → 주소 검색 → 건물 선택 → PDF 발급 순으로 진행한다.
            - 각 단계 실패 시 즉시 None을 반환한다.
            - 다운로드 경로는 self.pdf_dir (기본값: ~/Downloads).
        """
        self.pdf_path = None
        self._reset_selection_state()
        self.logger.info(
            "===== 건축물대장 발급 시작 - 주소: %s, 상세주소: %s =====",
            address,
            address_detail,
        )

        # 1단계: 세움터 접속
        def step1():
            self.driver.get(self.EAIS_URL)
            time.sleep(self.SLEEP_PAGE_LOAD)

        if not self.run_step(
            1,
            "main_page",
            step1,
            lambda: "eais.go.kr" in self.driver.current_url,
            "세움터 URL 확인",
        ):
            return None

        # 2단계: 인증 페이지로 이동
        # Nuxt.js SPA 특성상 headless에서 메인 버튼 클릭이 불가 → 직접 URL 이동
        # (메인 방문으로 쿠키/세션 세팅 후 이동하므로 실 사용자 흐름과 동일)
        def step2():
            self.driver.get(self.AUTH_URL)
            time.sleep(self.SLEEP_PAGE_LOAD)
            self.log_browser_context("step2_auth_page")

        if not self.run_step(
            2,
            "auth_page",
            step2,
            lambda: (
                "aza01" in self.driver.current_url
                or "BCIAAA02" in self.driver.current_url
            ),
            "인증 페이지 이동 확인",
        ):
            return None

        # 3단계: 정부 SSO 페이지로 이동
        def step3():
            login_btn = self.wait.until(
                EC.presence_of_element_located(
                    (By.XPATH, "//*[contains(text(), '로그인 하기')]")
                )
            )
            self.driver.execute_script("arguments[0].click();", login_btn)
            self.logger.info("로그인 하기 버튼 클릭")
            time.sleep(self.SLEEP_PAGE_LOAD)
            try:
                alert = WebDriverWait(self.driver, 1).until(EC.alert_is_present())
                self.logger.warning("Step 3 alert 감지: %s", alert.text)
                alert.accept()
                self.logger.info("Step 3 alert 닫기 완료")
                time.sleep(self.SLEEP_INPUT)
            except TimeoutException:
                pass
            self.logger.info("로그인 페이지 URL: %s", self.driver.current_url)
            self.log_browser_context("step3_sso_page")

        if not self.run_step(
            3,
            "sso_page",
            step3,
            lambda: (
                "awp" in self.driver.current_url
                or len(
                    self.driver.find_elements(
                        By.XPATH,
                        "//*[contains(., '아이디 로그인') and not(*[contains(., '아이디 로그인')])]",
                    )
                )
                > 0
            ),
            "SSO 또는 아이디 로그인 선택 페이지 이동 확인",
        ):
            return None

        # 4단계: 아이디 로그인 선택
        def step4():
            id_login_btn = self.wait.until(
                EC.presence_of_element_located(
                    (
                        By.XPATH,
                        "//*[contains(., '아이디 로그인') and not(*[contains(., '아이디 로그인')])]",
                    )
                )
            )
            self.driver.execute_script("arguments[0].click();", id_login_btn)
            self.logger.info("아이디 로그인 선택")
            time.sleep(self.SLEEP_PAGE_LOAD)
            self.logger.info(
                "아이디 로그인 버튼 클릭 후 URL: %s", self.driver.current_url
            )
            self.log_browser_context("step4_id_login_page")

        if not self.run_step(
            4,
            "id_login_page",
            step4,
            lambda: (
                len(self.driver.find_elements(By.XPATH, "//input[@type='password']"))
                > 0
            ),
            "아이디 로그인 페이지 이동 확인",
        ):
            return None

        # 5단계: ID/PW 입력 후 로그인 제출
        # 환경변수: EAIS_ID, EAIS_PASSWORD
        def step5():
            settings = get_settings()
            eais_id = settings.EAIS_ID
            eais_pw = settings.EAIS_PASSWORD
            if not eais_id or not eais_pw:
                raise ValueError(
                    "환경변수 EAIS_ID 또는 EAIS_PASSWORD가 설정되지 않았습니다."
                )

            # Vue.js v-model 반응성을 제대로 트리거하는 입력 헬퍼
            def vue_set_value(element: WebElement, value: str) -> None:
                """nativeInputValueSetter + input/change 이벤트로 Vue 반응성 트리거."""
                self.driver.execute_script(
                    """
                    var el = arguments[0];
                    var val = arguments[1];
                    var setter = Object.getOwnPropertyDescriptor(
                        window.HTMLInputElement.prototype, 'value'
                    ).set;
                    setter.call(el, val);
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                    """,
                    element,
                    value,
                )

            # ID 입력 (id="membId" 로 직접 지정)
            id_input = self.wait.until(
                EC.presence_of_element_located((By.ID, "membId"))
            )
            id_input.click()
            id_input.clear()
            vue_set_value(id_input, eais_id)
            self.logger.info(
                "ID 입력 완료 (입력값: %s)", id_input.get_attribute("value")
            )

            # PW 입력 (id="pwd" 로 직접 지정)
            pw_input = self.driver.find_element(By.ID, "pwd")
            pw_input.click()
            pw_input.clear()
            vue_set_value(pw_input, eais_pw)
            pw_val = pw_input.get_attribute("value")
            self.logger.info("PW 입력 완료 (길이: %d)", len(pw_val) if pw_val else 0)
            time.sleep(self.SLEEP_INPUT)

            # 클릭 전 스크린샷
            self.save_screenshot("mid_step5_before_submit")

            # 로그인 버튼 클릭 (class="login-btn" 으로 폼 버튼만 정확히 지정)
            # XPath '로그인' 텍스트 검색 시 헤더의 로그인 버튼이 먼저 잡힐 수 있어 class로 특정
            submit_btn = self.wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//button[contains(@class,'login-btn')]")
                )
            )
            self.logger.info(
                "로그인 버튼 class: %s, text: %s",
                submit_btn.get_attribute("class"),
                submit_btn.text,
            )
            submit_btn.click()
            self.logger.info("로그인 제출")
            # 로그인 응답 대기: URL에서 'awp'(SSO 로그인 페이지)가 사라질 때까지 최대 30초
            try:
                WebDriverWait(self.driver, 30).until(
                    lambda d: "awp" not in d.current_url
                )
                self.logger.info("로그인 성공, URL 전환 확인")
            except TimeoutException:
                self.logger.error("로그인 대기 타임아웃 (30초), 현재 URL: %s", self.driver.current_url)
            self.logger.info("로그인 후 URL: %s", self.driver.current_url)

        if not self.run_step(
            5,
            "after_login",
            step5,
            lambda: "awp" not in self.driver.current_url,
            "로그인 완료 후 발급 페이지 이동 확인",
        ):
            return None

        # 6단계: 건축물대장 발급 페이지 직접 이동
        # 메뉴 hover 방식 대신 직접 URL 이동 (더 안정적, headless 무관)
        # AUTH_URL의 returnUrl=%2Fbci%2FBCIAAA02L01 로 이 URL이 stable함을 확인
        def step6():
            self.driver.get(self.LEDGER_URL)
            time.sleep(self.SLEEP_PAGE_LOAD)
            # 발급 폼 특유 버튼(btnAddrSrch)이 나타날 때까지 대기
            self.wait.until(
                EC.presence_of_element_located(
                    (By.XPATH, "//button[contains(@class,'btnAddrSrch')]")
                )
            )
            self.logger.info(
                "건축물대장발급 폼 렌더링 완료 URL: %s", self.driver.current_url
            )
            self.clear_pending_ledger_complaints()

        if not self.run_step(
            6,
            "ledger_page",
            step6,
            lambda: "eais.go.kr" in self.driver.current_url,
            "건축물대장 발급 페이지 접근 확인",
        ):
            return None

        # 7단계: 도로명주소 팝업 열기 → id=keyword 입력 → 검색
        # btnAddrSrch 클릭 시 inline 팝업이 열리며 id=keyword input이 interactable 해짐
        def step7():
            addr_btn = self.wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//button[contains(@class,'btnAddrSrch')]")
                )
            )
            self.logger.info(
                "도로명주소 팝업 열기: class=%s", addr_btn.get_attribute("class")
            )
            self.driver.execute_script("arguments[0].click();", addr_btn)
            time.sleep(self.SLEEP_PAGE_LOAD)

            # 팝업 내 keyword input (id=keyword) 이 clickable 해질 때까지 대기
            keyword_input = self.wait.until(
                EC.element_to_be_clickable((By.ID, "keyword"))
            )
            self.logger.info(
                "keyword 입력 필드 준비: id=%s | placeholder=%s",
                keyword_input.get_attribute("id"),
                keyword_input.get_attribute("placeholder"),
            )
            # nav 메뉴가 input 좌표를 가릴 수 있으므로 JS click으로 intercept 우회
            self.driver.execute_script("arguments[0].click();", keyword_input)
            keyword_input.clear()
            # 시도와 상세주소(층/호)는 제외하되 시군구는 포함해 동명 도로명 충돌을 줄인다.
            search_keyword = self._build_address_search_keyword(address)
            keyword_input.send_keys(search_keyword)
            self.logger.info("주소 입력: %s", search_keyword)
            time.sleep(self.SLEEP_INPUT)

            # 팝업 내 '조회하기' 버튼 클릭
            # popAddrSearch 내 btnNormal 버튼 — 메인폼의 btnLarge '조회하기'와 구분
            popup_search_btn = self.wait.until(
                EC.element_to_be_clickable(
                    (
                        By.XPATH,
                        "//div[contains(@class,'popAddrSearch')]//button[contains(@class,'btnNormal')]"
                        "|//button[@title='조회하기' and contains(@class,'btnNormal')]",
                    )
                )
            )
            self.logger.info(
                "팝업 검색 버튼: '%s' class=%s",
                popup_search_btn.text.strip(),
                popup_search_btn.get_attribute("class"),
            )
            self.driver.execute_script("arguments[0].click();", popup_search_btn)
            time.sleep(self.SLEEP_PAGE_LOAD)

            # 검색 결과 목록 로깅 (addrList > ul > li 구조)
            results = self.driver.find_elements(
                By.XPATH,
                "//div[contains(@class,'addrList')]//li",
            )
            self.logger.info("팝업 검색 결과 수: %d", len(results))
            for i, r in enumerate(results[:5]):
                self.logger.info("  결과[%d]: %s", i, r.text.strip()[:80])

        if not self.run_step(
            7,
            "addr_popup_search",
            step7,
            None,
            "",
        ):
            return None

        # 8단계: addrList 내 '선택' 버튼 클릭 → 주소 선택 완료
        # HTML 구조: div.addrList > ul > li > button('선택')
        def step8():
            select_btn = self.wait.until(
                EC.element_to_be_clickable(
                    (
                        By.XPATH,
                        "//div[contains(@class,'addrList')]//button[normalize-space(text())='선택']",
                    )
                )
            )
            result_text = select_btn.find_element(By.XPATH, "..").text.strip()
            self.logger.info("주소 선택 항목: %s", result_text[:100])
            self.driver.execute_script("arguments[0].click();", select_btn)
            self.logger.info("선택 버튼 클릭 완료")

            # 팝업 완전 소멸 대기 (display:none or 사라짐)
            # time.sleep 고정 대기는 네트워크 상태에 따라 부족할 수 있으므로 명시적 대기 사용
            try:
                WebDriverWait(self.driver, 15).until(
                    EC.invisibility_of_element_located(
                        (
                            By.XPATH,
                            "//div[contains(@class,'popAddrSearch') and contains(@style,'block')]",
                        )
                    )
                )
                self.logger.info("팝업 닫힘 확인")
            except TimeoutException:
                self.logger.warning("팝업 닫힘 타임아웃 - 계속 진행")
            time.sleep(self.SLEEP_CLICK)  # 탭 렌더링 여유

            # complaintSelTab 건수 로깅
            tab_items = self.driver.find_elements(
                By.XPATH, "//ul[contains(@class,'complaintSelTab')]//li"
            )
            self.logger.info("건축물대장 종류 탭 수: %d", len(tab_items))
            for tab in tab_items:
                self.logger.info("  탭: %s", tab.text.strip()[:50])

        if not self.run_step(
            8,
            "addr_selected",
            step8,
            None,
            "",
        ):
            return None

        # 9단계: 건축물대장 종류 탭 선택 → 건물 목록 확인
        def step9():
            tabs = self._collect_ledger_tabs()
            self.logger.info("종류 탭 수: %d", len(tabs))
            for tab in tabs:
                self.logger.info(
                    "  탭: index=%s name=%s count=%s text=%s",
                    tab["index"],
                    tab["name"],
                    tab["count"],
                    str(tab["text"])[:80],
                )

            exclusive_row_selected = False
            target_address_detail = address_detail
            if not target_address_detail and "," in address:
                target_address_detail = address.split(",", 1)[1]

            exclusive_tab = self._find_first_available_tab(
                tabs, (self.LEDGER_TAB_EXCLUSIVE,)
            )
            if exclusive_tab:
                self._click_ledger_tab(exclusive_tab, "exclusive_available_probe")
                time.sleep(self.SLEEP_PAGE_LOAD)
                self.save_screenshot("mid_step9_exclusive_tab_probe")

                exclusive_row_selected = self._select_exclusive_row_by_address_detail(
                    target_address_detail
                )
                if exclusive_row_selected:
                    self.save_screenshot("mid_step9_exclusive_row_selected")
                else:
                    tabs = self._collect_ledger_tabs()
                    fallback_tab = self._find_first_available_tab(
                        tabs, self.LEDGER_TAB_FALLBACK_AFTER_EXCLUSIVE
                    )
                    if fallback_tab is None:
                        raise RuntimeError(
                            "전유부 row 매칭 실패 후 폴백할 수 있는 탭이 없습니다."
                        )
                    self.logger.info(
                        "전유부 row 매칭 실패 → 폴백 탭 선택: name=%s count=%s",
                        fallback_tab["name"],
                        fallback_tab["count"],
                    )
                    self.fallback_from = self.LEDGER_TAB_EXCLUSIVE
                    self.fallback_reason = "exclusive_row_match_failed"
                    self._click_ledger_tab(
                        fallback_tab, "exclusive_row_selection_failed_fallback"
                    )
            else:
                fallback_tab = self._find_first_available_tab(
                    tabs, self.LEDGER_TAB_FALLBACK_WITHOUT_EXCLUSIVE
                )
                if fallback_tab:
                    self._click_ledger_tab(
                        fallback_tab, "exclusive_absent_policy_fallback"
                    )
                elif tabs:
                    self.logger.info("모든 탭 건수 0 → 첫 번째 탭 클릭")
                    self._click_ledger_tab(tabs[0], "all_counts_zero_first_tab")
                else:
                    raise RuntimeError("건축물대장 종류 탭을 찾을 수 없습니다.")
            time.sleep(self.SLEEP_PAGE_LOAD)

            # ag-grid 건물 목록 로깅
            self.save_screenshot("mid_step9_building_list")
            building_rows = self.driver.find_elements(
                By.CSS_SELECTOR, ".ag-row[role='row']"
            )
            self.logger.info("ag-grid 건물 행 수: %d", len(building_rows))
            for i, row in enumerate(building_rows[:5]):
                self.logger.info("  건물[%d]: %s", i, row.text.strip()[:100])

            # 첫 번째 행 체크박스 선택 → 선택 없이 담기를 누르면 0건으로 cart에 추가 안 됨
            # 각 탭마다 별도의 .compSelTblBody 컨테이너 존재 (비활성 탭은 display:none)
            # ag-row[row-index='0']이 left-pinned(ag-hidden)/center/right-pinned 3개 컨테이너에 모두 존재하므로
            # 반드시 visible compSelTblBody 내부로 범위를 한정해야 함
            # 탭 전환 후 active compSelTblBody 대기
            # 프레임워크에 따라 'display:none' 또는 'display: none' 사용 가능
            if exclusive_row_selected:
                self.logger.info("전유부 매칭 row가 이미 선택되어 첫 번째 row 선택을 생략합니다.")
            else:
                if not self._select_fallback_row_by_address_detail(target_address_detail):
                    raise RuntimeError("fallback row를 선택하지 못했습니다.")

            # '신청할 민원 담기' 버튼 클릭 → complaintList에 건물 추가 → btnSubmit 활성화
            add_cart_btn = self.wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, "//button[contains(@class,'btnAddCart')]")
                )
            )
            self.logger.info(
                "신청 추가 버튼: '%s' class=%s",
                add_cart_btn.text.strip(),
                add_cart_btn.get_attribute("class"),
            )
            self.driver.execute_script("arguments[0].click();", add_cart_btn)
            self.logger.info("신청 추가 완료")
            time.sleep(self.SLEEP_CLICK)

            # 담기 성공 여부 확인 (total > em 이 0 이상이어야 btnSubmit 활성화)
            total_el = self.driver.find_elements(
                By.CSS_SELECTOR, ".complaintOrder .total em"
            )
            if total_el:
                self.logger.info("cart 건수: %s", total_el[0].text.strip())

        if not self.run_step(
            9,
            "building_type_selected",
            step9,
            None,
            "",
        ):
            return None

        # 10단계: 발급 신청 버튼 클릭 → 확인 페이지에서 '신청하기' → 신청내역(BCIAAA04L01) 이동
        # HTML flow:
        #   1) button.btnSubmit '건축물대장 발급 신청' 클릭 (cart 화면)
        #   2) 확인 페이지("건축물대장 발급(열람)") 전환 → isloading-overlay 대기
        #   3) button.btnNext.btn_blue '신청하기' 클릭 → BCIAAA04L01 이동
        def step10():
            issue_btn = self.wait.until(
                EC.element_to_be_clickable(
                    (
                        By.XPATH,
                        "//button[contains(@class,'btnSubmit') and contains(.,'발급')]"
                        "|//button[contains(.,'발급 신청') or contains(.,'발급신청')]",
                    )
                )
            )
            self.logger.info(
                "발급 버튼: '%s' class=%s",
                issue_btn.text.strip(),
                issue_btn.get_attribute("class"),
            )
            self.save_screenshot("mid_step10_before_issue")
            self.driver.execute_script("arguments[0].click();", issue_btn)
            time.sleep(self.SLEEP_PAGE_TRANSITION)

            # isloading-overlay 사라질 때까지 대기 후 '신청하기' 클릭
            try:
                WebDriverWait(self.driver, 15).until(
                    EC.invisibility_of_element_located(
                        (By.CSS_SELECTOR, ".isloading-overlay")
                    )
                )
            except TimeoutException:
                self.logger.warning("로딩 오버레이 타임아웃 - 계속 진행")

            submit_btn = self.wait.until(
                EC.element_to_be_clickable((By.CSS_SELECTOR, "button.btnNext.btn_blue"))
            )
            self.logger.info("신청하기 버튼 클릭: '%s'", submit_btn.text.strip())
            self.driver.execute_script("arguments[0].click();", submit_btn)

            # 신청내역 페이지(BCIAAA04L01) 이동 완료 대기
            try:
                WebDriverWait(self.driver, 60).until(
                    EC.invisibility_of_element_located(
                        (By.CSS_SELECTOR, ".isloading-overlay, .loading")
                    )
                )
            except TimeoutException:
                self.logger.warning("신청하기 로딩 타임아웃 - 계속 진행")
            time.sleep(self.SLEEP_PAGE_TRANSITION)
            self.logger.info("신청 후 URL: %s", self.driver.current_url)

        if not self.run_step(10, "applied", step10, None, ""):
            return None

        # 11단계: 신청내역(BCIAAA04L01)에서 발급 버튼 클릭 → PDF 다운로드
        # 신청내역 테이블: <p>총 <span>N</span>건의 발급이력...</p> + button '발급'
        # XPath text() 버그 주의: contains(text(),'...')는 첫 번째 텍스트 노드만 확인
        # → contains(.,'...') 사용 (요소 전체 텍스트 컨텐트 검사)
        def step11():
            # 신청내역 테이블 로드 완료 대기
            self.wait.until(
                EC.presence_of_element_located(
                    (By.XPATH, "//p[contains(.,'건의 발급이력')]")
                )
            )
            self.save_screenshot("mid_step11_issue_list")

            # 신청 직후 최신 행이 잠시 '처리중'일 수 있다. 테이블 전체의 첫
            # '발급' 링크를 잡으면 아래쪽 과거 발급건을 클릭하므로, 첫 데이터
            # 행 안의 발급 링크가 활성화될 때까지 기다린다.
            first_row_issue_link_xpath = (
                "(//p[contains(.,'건의 발급이력')]/following::table[1]//tr[td])[1]"
                "//a[@title='발급' and contains(@class,'tbsBadge')]"
            )
            issue_result_btn = WebDriverWait(self.driver, 60).until(
                EC.element_to_be_clickable((By.XPATH, first_row_issue_link_xpath))
            )
            self.logger.info(
                "신청내역 최신 행 발급 링크 클릭: '%s'",
                issue_result_btn.text.strip(),
            )
            self.driver.execute_script("arguments[0].click();", issue_result_btn)
            time.sleep(self.SLEEP_PAGE_TRANSITION)

            # 새 창(HTML 보고서 뷰어) 확인 후 전환
            handles = self.driver.window_handles
            self.logger.info("발급 후 창 수: %d", len(handles))
            if len(handles) > 1:
                self.driver.switch_to.window(handles[-1])
                self.logger.info("보고서 뷰어 URL: %s", self.driver.current_url)
            # ClipReport 뷰어 로딩 완료 대기.
            # m_reportHashMap이 초기화되고 canvas가 렌더링(width > 0)되면 준비 완료.
            # export 버튼은 자동화 환경에서 disabled 유지되므로 버튼 상태는 체크하지 않음.
            WebDriverWait(self.driver, 60).until(
                lambda d: d.execute_script(
                    "var keys = Object.keys(window.m_reportHashMap || {});"
                    "if (!keys.length) return false;"
                    "var canvas = document.querySelector('canvas');"
                    "return canvas && canvas.width > 0;"
                )
            )
            self.logger.info("ClipReport 뷰어 렌더링 완료")

            # --incognito 에서 Chrome prefs가 무시되므로 CDP로 다운로드 경로 강제 지정.
            # Page.setDownloadBehavior는 현재 탭(뷰어 창)에 적용됨.
            self.driver.execute_cdp_cmd(
                "Page.setDownloadBehavior",
                {"behavior": "allow", "downloadPath": self.pdf_dir},
            )
            self.logger.info("CDP 다운로드 경로 설정: %s", self.pdf_dir)

            # 다운로드 전 pdf_dir의 현재 PDF 목록 스냅샷
            before = set(glob.glob(os.path.join(self.pdf_dir, "*.pdf")))
            self.driver.execute_script(
                "var keys = Object.keys(m_reportHashMap);"
                "m_reportHashMap[keys[0]].pdfDownLoad();"
            )
            self.logger.info("pdfDownLoad() 호출")

            # 다운로드 완료 대기 (최대 60초):
            # .crdownload 임시 파일이 사라지고 새 .pdf 파일이 생길 때까지 폴링
            pdf_filename = f"building_ledger_{self.timestamp}.pdf"
            dest_path = os.path.join(self.pdf_dir, pdf_filename)
            for _ in range(120):  # 0.5s × 120 = 60s
                time.sleep(0.5)
                crdownloads = glob.glob(os.path.join(self.pdf_dir, "*.crdownload"))
                new_pdfs = set(glob.glob(os.path.join(self.pdf_dir, "*.pdf"))) - before
                if new_pdfs and not crdownloads:
                    downloaded = sorted(new_pdfs, key=os.path.getmtime)[-1]
                    os.rename(downloaded, dest_path)
                    self.pdf_path = dest_path
                    self.logger.info(
                        "PDF 저장 완료 (%d bytes): %s",
                        os.path.getsize(dest_path),
                        dest_path,
                    )
                    break
            else:
                self.logger.error("PDF 다운로드 타임아웃 (60초)")

        if not self.run_step(11, "pdf_downloaded", step11, None, ""):
            return None

        self.logger.info("===== 건축물대장 발급 완료 =====")
        if not self.pdf_path:
            return None
        return LedgerIssueResult(
            pdf_path=self.pdf_path,
            ledger_type=self.selected_ledger_type,
            selected_tab_name=self.selected_tab_name,
            selected_reason=self.selected_reason or "unknown",
            selected_row_text=self.selected_row_text,
            fallback_from=self.fallback_from,
            fallback_reason=self.fallback_reason,
        )

    def quit(self) -> None:
        """브라우저를 종료한다.

        Input:
            없음

        Output:
            None

        Exception:
            없음

        Description:
            - WebDriver 세션을 종료하고 브라우저 프로세스를 닫는다.
            - run() 완료 후 반드시 호출해야 리소스 누수가 없다.
        """
        self.driver.quit()


if __name__ == "__main__":
    start_time = time.time()
    bot = BuildingLedgerBot(headless=True)
    try:
        pdf = bot.run("서울특별시 영등포구 국회대로53길 24-12, 제4층 제403호")
        if pdf:
            bot.logger.info("===== PDF 저장 완료: %s =====", pdf)
        else:
            bot.logger.error("PDF 저장 실패 또는 미확인")
    except Exception as e:
        bot.logger.critical("치명적 오류[%s]: %s", type(e).__name__, e)
        bot.save_screenshot("fatal_error")
    finally:
        elapsed = time.time() - start_time
        minutes, seconds = divmod(elapsed, 60)
        bot.logger.info(
            "총 소요 시간: %d분 %.1f초 (%.1f초)", int(minutes), seconds, elapsed
        )
        bot.logger.info("WebDriver 종료")
        bot.quit()
