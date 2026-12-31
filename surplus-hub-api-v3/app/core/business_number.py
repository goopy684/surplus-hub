"""사업자등록번호 형식·체크섬 검증. 실제 영업 상태(국세청 조회)는 확인하지 않는다."""

import re


def validate_korean_business_number(raw: str) -> str:
    """Validate 10-digit Korean Business Registration Number (사업자등록번호) checksum."""
    digits = re.sub(r"[\s-]", "", raw or "")
    if len(digits) != 10 or not digits.isdigit() or digits.startswith("000"):
        raise ValueError("유효하지 않은 사업자등록번호 형식입니다. (10자리 숫자 필요)")

    weights = [1, 3, 7, 1, 3, 7, 1, 3, 5]
    nums = [int(c) for c in digits]
    checksum = sum(nums[i] * weights[i] for i in range(9))
    checksum += (nums[8] * 5) // 10
    expected_check_digit = (10 - (checksum % 10)) % 10

    if nums[9] != expected_check_digit:
        raise ValueError("사업자등록번호 진위 확인(체크섬)에 실패했습니다. 번호를 다시 확인해주세요.")

    return f"{digits[:3]}-{digits[3:5]}-{digits[5:]}"
