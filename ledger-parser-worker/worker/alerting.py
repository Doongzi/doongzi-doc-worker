import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.error import URLError
from urllib.request import Request, urlopen

from worker.config import settings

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
    """Discord Webhook으로 운영 알림 메시지를 발송합니다."""
    webhook_url = settings.DISCORD_ALERT_WEBHOOK_URL
    if not webhook_url:
        logger.warning(
            "[alerting] DISCORD_ALERT_WEBHOOK_URL 미설정, 알림 skip: %s", title
        )
        return

    now_utc = datetime.now(timezone.utc)
    now_kst = now_utc.astimezone(timezone(timedelta(hours=9)))

    field_list = [{"name": "환경", "value": settings.ENV_MODE, "inline": True}]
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
