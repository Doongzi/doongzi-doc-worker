import json
import logging
import os
from datetime import datetime, timezone
from typing import Literal
from urllib.error import URLError
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

_LEVEL_COLORS = {
    "critical": 0xED4245,
    "warning": 0xFEE75C,
    "info": 0x5865F2,
}


def send_discord_alert(
    title: str,
    description: str,
    level: Literal["critical", "warning", "info"] = "critical",
    fields: dict[str, str] | None = None,
) -> None:
    """
    Discord Webhook으로 운영 알림 메시지를 발송합니다.

    Input:
        title (str): 알림 제목 (Discord embed title)
        description (str): 알림 본문
        level (Literal["critical", "warning", "info"]): 심각도 — embed 색상 결정에 사용 (기본값: "critical")
        fields (dict[str, str] | None): 추가 컨텍스트 필드. key=필드명, value=필드값으로 inline 표시 (기본값: None)

    Output:
        None

    Exception:
        없음 — 발송 실패 시 예외를 raise하지 않고 로그만 남김.
        알림 실패가 호출 측 태스크에 영향을 주지 않도록 의도된 설계.

    Description:
        - DISCORD_ALERT_WEBHOOK_URL 환경변수가 없으면 경고 로그만 남기고 skip한다.
        - Discord embed 형식으로 전송하며 level별 색상을 적용한다.
        - 표준 라이브러리(urllib)만 사용하므로 추가 의존성이 없다.
    """
    webhook_url = os.environ.get("DISCORD_ALERT_WEBHOOK_URL")
    if not webhook_url:
        logger.warning(
            "[alerting] DISCORD_ALERT_WEBHOOK_URL 미설정, 알림 skip: %s", title
        )
        return

    embed: dict = {
        "title": title,
        "description": description,
        "color": _LEVEL_COLORS.get(level, _LEVEL_COLORS["critical"]),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if fields:
        embed["fields"] = [
            {"name": k, "value": v, "inline": True} for k, v in fields.items()
        ]

    payload = json.dumps({"embeds": [embed]}).encode("utf-8")

    try:
        req = Request(
            webhook_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as resp:
            if resp.status not in (200, 204):
                logger.warning(
                    "[alerting] Discord 응답 비정상: status=%d, title=%s",
                    resp.status,
                    title,
                )
    except URLError:
        logger.exception("[alerting] Discord 발송 실패 (네트워크): %s", title)
    except Exception:
        logger.exception("[alerting] Discord 발송 실패: %s", title)
