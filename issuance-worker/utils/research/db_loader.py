"""research 모듈용 DB 로더.

운영 DB/로컬 컨테이너에서 nest.address_road/address_detail을 읽어
research sweep 입력을 생성한다. 운영 이슈 경로(worker.tasks)가 동일하게
사용하는 build_registry_search_address를 그대로 사용해 "프로덕션 입력"을
그대로 재현한다.
"""

import asyncio
import hashlib
from dataclasses import dataclass

from sqlalchemy import select

from worker.db import get_session_factory
from worker.models.nest import Nest
from worker.registry_address import build_registry_search_address


@dataclass(frozen=True)
class NestAddressRow:
    nest_id: str
    address_road: str
    address_detail: str | None
    search_address: str  # build_registry_search_address 결과 (baseline 입력)
    key: str  # sha1(search_address) — 파일명/dedupe 키


async def _fetch_all_nests_async() -> list[NestAddressRow]:
    factory = get_session_factory()
    async with factory() as session:
        result = await session.execute(
            select(Nest.id, Nest.address_road, Nest.address_detail)
        )
        rows = result.all()
    items: list[NestAddressRow] = []
    for nest_id, road, detail in rows:
        search_addr = build_registry_search_address(road, detail)
        key = hashlib.sha1(search_addr.encode("utf-8")).hexdigest()[:12]
        items.append(
            NestAddressRow(
                nest_id=str(nest_id),
                address_road=road,
                address_detail=detail,
                search_address=search_addr,
                key=key,
            )
        )
    return items


def fetch_all_nests() -> list[NestAddressRow]:
    """동기 래퍼. research 스크립트가 Selenium(sync) 컨텍스트에서 한 번 호출용."""
    return asyncio.run(_fetch_all_nests_async())