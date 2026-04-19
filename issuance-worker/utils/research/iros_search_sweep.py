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

    def _submit_search_and_wait(self, address: str, grid_timeout: int) -> bool:
        cleaned = self.preprocess_address(address)
        addr_input = self.wait.until(
            EC.presence_of_element_located((By.XPATH, self.XPATH_ADDRESS_INPUT))
        )
        addr_input.click()
        addr_input.clear()
        addr_input.send_keys(cleaned + Keys.RETURN)
        time.sleep(self.SLEEP_INPUT)
        # 도로명-only variant 검색은 결과가 많아 message_popup이 뜬다.
        # ("검색결과가 많아 소재지번 확인이 어려울 수 있습니다 / 확인 / 취소")
        # prod 봇은 상세주소까지 넣어 결과가 적으므로 이 모달을 타지 않는다.
        # 모달 렌더링에 수 초 걸리므로 최대 10초 폴링.
        deadline = time.time() + 10
        confirm_btn = None
        while time.time() < deadline:
            confirm_btn = self.find_visible(
                "//*[contains(@id, 'message_popup')]//a[contains(@id, 'btn_confirm2')]"
            )
            if confirm_btn:
                break
            time.sleep(0.3)
        if confirm_btn:
            self.smart_click(confirm_btn, "검색결과 많음 안내 확인 버튼")
            time.sleep(self.SLEEP_INPUT)
        self.wait_for_loading(timeout=15)
        time.sleep(1)
        return self.wait_for_grid_ready(self.SRCH_GRID, timeout=grid_timeout)

    def _search_address(self, address: str) -> bool:
        wait_ok = {"value": False}

        def step3() -> None:
            wait_ok["value"] = self._submit_search_and_wait(address, grid_timeout=30)

        return self.run_step(
            3,
            "search_result",
            step3,
            lambda: wait_ok["value"],
            "검색 결과 그리드 행 렌더링 확인",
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

    def _research(self, address: str, idx: int) -> bool:
        """세션 재사용: 이미 열린 검색 페이지의 input만 교체해 재검색한다."""
        wait_ok = {"value": False}

        def step() -> None:
            wait_ok["value"] = self._submit_search_and_wait(address, grid_timeout=30)

        return self.run_step(
            100 + idx,
            f"research_{idx:02d}",
            step,
            lambda: wait_ok["value"],
            "재검색 결과 그리드 행 렌더링 확인",
        )

    def _restart_browser(self) -> None:
        """현 브라우저 세션을 폐기하고 새로 띄운다. 긴 타임아웃 대신 빠른 재시도 용도."""
        self.logger.warning("브라우저 세션 재시작")
        try:
            self.driver.quit()
        except Exception as e:
            self.logger.warning(f"driver.quit 실패(무시): {e}")
        self._init_driver()

    def _safe_open_search_page(self) -> bool:
        """MainPageLoadError 등 예외도 False로 흡수해 sweep 루프가 죽지 않게 한다."""
        try:
            return self._open_search_page()
        except Exception as e:
            self.logger.warning(f"_open_search_page 실패(무시하고 계속): {e}")
            return False

    def _run_one(self, address: str, idx: int, reuse: bool, max_retries: int = 1) -> dict:
        attempt = 0
        status = "OK"
        rows: list[dict] = []
        current_reuse = reuse
        while True:
            searched = (
                self._research(address, idx)
                if current_reuse
                else self._search_address(address)
            )
            if searched:
                rows = self._collect_rows()
                status = "OK"
                break
            attempt += 1
            if attempt > max_retries:
                status = "RETRY_EXHAUSTED"
                break
            self._restart_browser()
            if not self._open_search_page():
                status = "NAVIGATION_FAILED"
                break
            current_reuse = False  # 재시작 후엔 새 세션이라 첫 검색
        return {
            "index": idx,
            "address": address,
            "cleaned_address": self.preprocess_address(address),
            "reused_session": reuse,
            "attempts": attempt + 1,
            "status": status,
            "row_count": len(rows),
            "rows": rows,
        }

    def sweep_one(self, address: str) -> dict:
        self.logger.info(f"===== sweep_one 시작 - address: {address} =====")
        if not self._open_search_page():
            result = {
                "index": 0,
                "address": address,
                "cleaned_address": self.preprocess_address(address),
                "reused_session": False,
                "status": "NAVIGATION_FAILED",
                "row_count": 0,
                "rows": [],
            }
        else:
            result = self._run_one(address, idx=0, reuse=False)
        out_path = os.path.join(self.session_dir, "result.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        self.logger.info(f"결과 저장: {out_path}")
        return result

    def sweep_many(self, addresses: list[str]) -> list[dict]:
        self.logger.info(f"===== sweep_many 시작 - count={len(addresses)} =====")
        results: list[dict] = []
        nav_ok = self._open_search_page()
        for idx, addr in enumerate(addresses):
            if not nav_ok:
                results.append(
                    {
                        "index": idx,
                        "address": addr,
                        "cleaned_address": self.preprocess_address(addr),
                        "reused_session": idx > 0,
                        "status": "NAVIGATION_FAILED",
                        "row_count": 0,
                        "rows": [],
                    }
                )
                continue
            results.append(self._run_one(addr, idx=idx, reuse=idx > 0))
        out_path = os.path.join(self.session_dir, "results.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        self.logger.info(f"결과 저장: {out_path} (count={len(results)})")
        return results

    def sweep_db_all(
        self,
        results_dir: str,
        limit: int | None = None,
        reuse_session: bool = True,
    ) -> dict:
        """DB nest 전체를 베이스라인(프로덕션) 입력으로 검색한다.

        - 입력은 worker.registry_address.build_registry_search_address 결과.
        - results_dir/<key>.json이 이미 있으면 skip (재실행 idempotent).
        - 실행 중 실패해도 다음 실행에서 남은 건만 이어서 처리 가능.
        - limit 지정 시 앞에서 N건만 처리 (디버그·부분 실행용).
        - reuse_session=False 시 매 entry마다 main page → 검색 페이지 재진입(step1+2).
          브라우저 재시작 없이 DOM만 리셋하므로 세션 state는 클리어되고 rate-limit 위험은 낮음.
          세션 오염 디버깅·클린 데이터 수집용.
        """
        from utils.research.db_loader import fetch_all_nests

        os.makedirs(results_dir, exist_ok=True)
        nests = fetch_all_nests()
        if limit is not None:
            nests = nests[:limit]
        self.logger.info(
            f"===== sweep_db_all 시작 - total={len(nests)}, reuse_session={reuse_session}, results_dir={results_dir} ====="
        )

        to_run = []
        skipped = 0
        for n in nests:
            target = os.path.join(results_dir, f"{n.key}.json")
            if os.path.exists(target):
                skipped += 1
                continue
            to_run.append(n)
        self.logger.info(f"dedupe: skipped={skipped}, to_run={len(to_run)}")

        if not to_run:
            return {"total": len(nests), "skipped": skipped, "processed": 0, "failed": 0}

        nav_ok = self._safe_open_search_page()
        processed = 0
        failed = 0
        for idx, n in enumerate(to_run):
            if not reuse_session and idx > 0:
                self._restart_browser()
                time.sleep(3)
                nav_ok = self._safe_open_search_page()
            if not nav_ok:
                record = {
                    "index": idx,
                    "nest_id": n.nest_id,
                    "key": n.key,
                    "address_road": n.address_road,
                    "address_detail": n.address_detail,
                    "search_address": n.search_address,
                    "reused_session": reuse_session and idx > 0,
                    "status": "NAVIGATION_FAILED",
                    "row_count": 0,
                    "rows": [],
                }
            else:
                reuse = reuse_session and idx > 0
                r = self._run_one(n.search_address, idx=idx, reuse=reuse)
                record = {
                    "index": idx,
                    "nest_id": n.nest_id,
                    "key": n.key,
                    "address_road": n.address_road,
                    "address_detail": n.address_detail,
                    "search_address": n.search_address,
                    **{k: v for k, v in r.items() if k not in ("index", "address", "cleaned_address")},
                }
                if record["status"] != "OK":
                    failed += 1
            with open(os.path.join(results_dir, f"{n.key}.json"), "w", encoding="utf-8") as f:
                json.dump(record, f, ensure_ascii=False, indent=2)
            processed += 1

        summary = {
            "total": len(nests),
            "skipped": skipped,
            "processed": processed,
            "failed": failed,
        }
        self.logger.info(f"sweep_db_all 완료: {summary}")
        return summary


def main() -> None:
    # 세션 재사용 검증용: 전혀 다른 지역 2개를 연달아 검색.
    # 2번째 결과가 1번째와 다른 지역이어야 재사용 성공.
    test_addresses = [
        "서울특별시 금천구 디지털로12길 15 1130호",
        "서울특별시 중구 세종대로 110",
    ]
    bot = IrosSearchSweepBot(headless=False)
    try:
        bot.sweep_many(test_addresses)
    finally:
        try:
            bot.driver.quit()
        except Exception:
            pass


def main_db() -> None:
    """DB 전수조회 엔트리. 결과는 ~/doongzi_debug_outputs/iros_sweep_results/."""
    results_dir = os.path.join(
        os.path.expanduser("~"), "doongzi_debug_outputs", "iros_sweep_results"
    )
    bot = IrosSearchSweepBot(headless=True)
    try:
        bot.sweep_db_all(results_dir)
    finally:
        try:
            bot.driver.quit()
        except Exception:
            pass


def main_db_fresh() -> None:
    """DB 전수조회 엔트리 (세션 재사용 OFF). 매 entry마다 브라우저 재시작."""
    results_dir = os.path.join(
        os.path.expanduser("~"), "doongzi_debug_outputs", "iros_sweep_results"
    )
    bot = IrosSearchSweepBot(headless=True)
    try:
        bot.sweep_db_all(results_dir, reuse_session=False)
    finally:
        try:
            bot.driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()