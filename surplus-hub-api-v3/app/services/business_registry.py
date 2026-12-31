"""국세청 사업자등록 상태조회 (공공데이터포털 15081808).

NTS_API_KEY가 없으면 조회하지 않는다. 이때는 번호의 형식과 체크섬만 확인한 상태다.
"""

import logging

import httpx

from app.core.business_number import validate_korean_business_number
from app.core.config import settings

logger = logging.getLogger(__name__)

STATUS_URL = "https://api.odcloud.kr/api/nts-businessman/v1/status"
ACTIVE = "01"  # b_stt_cd: 01 계속, 02 휴업, 03 폐업, 빈 값은 미등록
_INACTIVE = {"02": "휴업 중인 사업자등록번호입니다", "03": "폐업한 사업자등록번호입니다"}


class BusinessLookupError(Exception):
    """국세청에 확인하지 못했다. 번호가 틀렸다는 뜻이 아니다."""


def verify_business_number(raw: str) -> str:
    """영업 중인 사업자등록번호면 숫자 10자리를 돌려준다. 아니면 ValueError(사용자에게 보여줄 문구)."""
    number = validate_korean_business_number(raw).replace("-", "")
    if not settings.NTS_API_KEY:
        return number
    try:
        response = httpx.post(
            STATUS_URL, params={"serviceKey": settings.NTS_API_KEY}, json={"b_no": [number]}, timeout=10,
        )
        response.raise_for_status()
        row = response.json()["data"][0]
        if row["b_no"] != number:
            raise KeyError("b_no")
        status = row["b_stt_cd"]
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
        # 예외 문구에는 serviceKey가 든 URL이 있어 종류만 남긴다
        logger.error("국세청 사업자 상태조회 실패: %s", type(e).__name__)
        raise BusinessLookupError("국세청 확인이 늦어지고 있습니다. 잠시 뒤 다시 시도해 주세요") from None
    if status != ACTIVE:
        raise ValueError(_INACTIVE.get(status, "국세청에 등록되지 않은 사업자등록번호입니다"))
    return number
