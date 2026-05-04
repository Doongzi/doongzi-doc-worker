import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.error import URLError
from urllib.request import Request, urlopen

from worker.config import get_settings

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
        fields (dict[str, str] | None): 추가 컨텍스트 필드. key=필드명, value=필드값으로 코드 블록 테이블에 표시 (기본값: None)

    Output:
        None

    Exception:
        없음 — 발송 실패 시 예외를 raise하지 않고 로그만 남김.
        알림 실패가 호출 측 태스크에 영향을 주지 않도록 의도된 설계.

    Description:
        - DISCORD_ALERT_WEBHOOK_URL 환경변수가 없으면 경고 로그만 남기고 skip한다.
        - Discord embed 형식으로 전송하며 level별 색상을 적용한다.
        - 표준 라이브러리(urllib)만 사용하므로 추가 의존성이 없다.
        - Discord가 Python-urllib User-Agent를 403으로 차단하므로 DiscordBot User-Agent를 명시한다.
    """
    settings = get_settings()
    webhook_url = settings.DISCORD_ALERT_WEBHOOK_URL
    if not webhook_url:
        logger.warning(
            "[alerting] DISCORD_ALERT_WEBHOOK_URL 미설정, 알림 skip: %s", title
        )
        return

    now_utc = datetime.now(timezone.utc)
    now_kst = now_utc.astimezone(timezone(timedelta(hours=9)))
    env_mode = settings.ENV_MODE

    field_list = [{"name": "환경", "value": env_mode, "inline": True}]
    field_list += [
        {"name": k, "value": v, "inline": True} for k, v in (fields or {}).items()
    ]
    field_list.append(
        {
            "name": "시각",
            "value": now_kst.strftime("%Y-%m-%d %H:%M:%S KST"),
            "inline": True,
        }
    )

    embed: dict = {
        "title": title,
        "description": f"{description}\n​",
        "color": _LEVEL_COLORS.get(level, _LEVEL_COLORS["critical"]),
        "timestamp": now_utc.isoformat(),
        "fields": field_list,
    }

    payload = json.dumps({"embeds": [embed]}).encode("utf-8")

    try:
        req = Request(
            webhook_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "DiscordBot (doongzi, 1.0)",
            },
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
