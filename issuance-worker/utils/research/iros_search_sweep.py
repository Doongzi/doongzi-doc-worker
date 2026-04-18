"""IROS 주소 검색 결과 수집 research 모듈.

SimpleIrosBot의 step1~3(메인 접속 → 열람·발급 이동 → 주소 입력/검색)만 재수행하고,
step4 이후 발급 플로우는 진입하지 않는다. 검색 결과 그리드의 모든 행을 수집해
세션 디렉토리에 JSON으로 덤프한다. 1차 실행은 쌓인 PNG/HTML 샘플을 통해
DOM 구조·세션 재사용 전략을 확정하기 위한 용도이며, variant 생성이나 DB 전수조회는
추후 샘플 분석 이후 확정한다.
"""

import json
import os
import time

from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC

from utils.automatic_issuance.registry_issuance import MainPageLoadError, SimpleIrosBot


class IrosSearchSweepBot(SimpleIrosBot):
    def __init__(self, headless: bool = False) -> None:
        super().__init__(headless=headless, session_prefix="iros_search_sweep")

    def _open_search_page(self) -> bool:
        def step1() -> None:
            self.driver.get("https://www.iros.go.kr/index.jsp")
            time.sleep(self.SLEEP_PAGE_LOAD)

        if not self.run_step(
            1,
            "main_page",
            step1,
            lambda: "iros" in self.driver.current_url,
            "URL에 iros 포함 확인",
            raise_step_error=True,
            step_error_cls=MainPageLoadError,
        ):
            return False

        def step2() -> None:
            self.wait_for_loading()
            self.click_by_text("열람", "span", "열람 드롭다운")
            time.sleep(self.SLEEP_CLICK)
            self.click_by_text("열람·발급", "a", "부동산 열람·발급 메뉴")
            self.wait_for_loading()
            time.sleep(self.SLEEP_SCROLL)

        return self.run_step(
            2,
            "issue_page",
            step2,
            lambda: self.element_exists(By.XPATH, self.XPATH_ADDRESS_INPUT),
            "주소 입력란 존재 확인",
        )

    def _search_address(self, address: str) -> bool:
        def step3() -> None:
            cleaned = self.preprocess_address(address)
            addr_input = self.wait.until(
                EC.presence_of_element_located((By.XPATH, self.XPATH_ADDRESS_INPUT))
            )
            addr_input.click()
            addr_input.send_keys(cleaned + Keys.RETURN)
            if not self.wait_for_grid_ready(self.SRCH_GRID, timeout=30):
                self.logger.warning("그리드 렌더링 대기 실패 → sleep(2) 폴백")
                time.sleep(2)

        return self.run_step(
            3,
            "search_result",
            step3,
            lambda: self.element_exists(By.ID, self.SRCH_GRID),
            "검색 결과 그리드 컨테이너 존재 확인",
        )

    def _collect_rows(self) -> list[dict]:
        """검색 결과 그리드의 모든 행을 수집한다.

        결과가 0개인 경우(빈 그리드)도 유효한 데이터로 간주하고 빈 리스트를 반환한다.
        DOM 구조는 1차 샘플 분석 전까지는 tbody > tr 전수 + td 텍스트 배열만 기록.
        """
        rows = self.driver.find_elements(
            By.CSS_SELECTOR,
            f"#{self.SRCH_GRID} tbody tr.grid_body_row",
        )
        collected: list[dict] = []
        for idx, row in enumerate(rows):
            try:
                cells = [c.text for c in row.find_elements(By.TAG_NAME, "td")]
                collected.append({"index": idx, "cells": cells})
            except Exception as e:
                self.logger.warning(f"행 파싱 실패 idx={idx}: {e}")
                collected.append({"index": idx, "cells": [], "error": str(e)})
        return collected

    def sweep_one(self, address: str) -> dict:
        self.logger.info(f"===== sweep_one 시작 - address: {address} =====")
        status = "OK"
        if not self._open_search_page():
            status = "NAVIGATION_FAILED"
            rows: list[dict] = []
        elif not self._search_address(address):
            status = "SEARCH_FAILED"
            rows = []
        else:
            rows = self._collect_rows()

        result = {
            "address": address,
            "cleaned_address": self.preprocess_address(address),
            "status": status,
            "row_count": len(rows),
            "rows": rows,
        }
        out_path = os.path.join(self.session_dir, "result.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        self.logger.info(f"결과 저장: {out_path} (rows={len(rows)})")
        return result


def main() -> None:
    test_addresses = [
        "서울특별시 금천구 디지털로12길 15 1130호",
    ]
    bot = IrosSearchSweepBot(headless=False)
    try:
        for addr in test_addresses:
            bot.sweep_one(addr)
    finally:
        try:
            bot.driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()