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

from selenium import webdriver
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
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

    def save_screenshot(self, step_name: str) -> None:
        """현재 페이지 스크린샷(PNG)과 HTML을 저장한다.

        Input:
            step_name (str): 파일명에 사용할 단계 이름

        Output:
            None

        Exception:
            없음

        Description:
            - {session_dir}/{step_name}.png, {session_dir}/{step_name}.html로 저장한다.
        """
        base = os.path.join(self.session_dir, step_name)
        self.driver.save_screenshot(f"{base}.png")
        with open(f"{base}.html", "w", encoding="utf-8") as f:
            f.write(self.driver.page_source)
        self.logger.info("스크린샷 저장: %s", step_name)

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

    def run(self, address: str) -> str | None:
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
        self.logger.info("===== 건축물대장 발급 시작 - 주소: %s =====", address)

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
            # 도로명 + 번지만 입력 (예: '봉은사로 524')
            # 쉼표 앞부분(층·호수 제거) 후 마지막 2토큰 = 도로명 + 번지
            # 예: '국회대로53길 24-12, 제4층 제403호' → '국회대로53길 24-12'
            road_name = " ".join(address.split(",")[0].split()[-2:])
            keyword_input.send_keys(road_name)
            self.logger.info("주소 입력: %s", road_name)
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
            # 건수(em)가 0 이상인 첫 번째 탭 클릭
            tab_items = self.driver.find_elements(
                By.XPATH, "//ul[contains(@class,'complaintSelTab')]//li"
            )
            self.logger.info("종류 탭 수: %d", len(tab_items))
            selected = False
            for tab in tab_items:
                tab_text = tab.text.strip()
                self.logger.info("  탭 텍스트: %s", tab_text)
                # 건수가 0이 아닌 탭 선택 (숫자만 추출)
                nums = re.findall(r"\d+", tab_text)
                if nums and int(nums[0]) > 0:
                    # JS click은 프레임워크 이벤트를 발동하지 못하므로 ActionChains 사용
                    self.driver.execute_script(
                        "arguments[0].scrollIntoView({block:'center'});", tab
                    )
                    time.sleep(0.3)
                    ActionChains(self.driver).move_to_element(tab).click().perform()
                    self.logger.info("탭 선택: %s", tab_text)
                    selected = True
                    break
            if not selected:
                self.logger.info("모든 탭 건수 0 → 첫 번째 탭 클릭")
                if tab_items:
                    self.driver.execute_script(
                        "arguments[0].scrollIntoView({block:'center'});", tab_items[0]
                    )
                    time.sleep(0.3)
                    ActionChains(self.driver).move_to_element(
                        tab_items[0]
                    ).click().perform()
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
            active_tab_body = self.wait.until(
                EC.presence_of_element_located(
                    (
                        By.XPATH,
                        "//div[contains(@class,'compSelTblBody')"
                        " and not(contains(@style,'display:none'))"
                        " and not(contains(@style,'display: none'))]",
                    )
                )
            )
            first_row_cb = active_tab_body.find_element(
                By.CSS_SELECTOR,
                ".ag-center-cols-container .ag-row[row-index='0'] .ag-checkbox-input-wrapper",
            )
            # JS execute_script click은 click 이벤트 하나만 dispatch →
            # ag-grid는 mousedown→mouseup→click 시퀀스가 필요하므로 ActionChains 사용
            self.driver.execute_script(
                "arguments[0].scrollIntoView({block:'center',inline:'center'});",
                first_row_cb,
            )
            time.sleep(self.SLEEP_INPUT)
            ActionChains(self.driver).move_to_element(first_row_cb).click().perform()
            self.logger.info("첫 번째 건물 행 체크박스 ActionChains 클릭 완료")
            time.sleep(self.SLEEP_CLICK)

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
        return self.pdf_path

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
