"""계좌번호처럼 저장 시 암호화해야 하는 값(개인정보의 안전성 확보조치 기준 제7조)용 AES-256-GCM."""

import base64
import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import settings

_PREFIX = "v1:"  # 키를 교체할 때 어떤 방식으로 암호화한 값인지 구분한다
_NONCE_BYTES = 12


class CryptoConfigError(Exception):
    """PII_ENCRYPTION_KEY가 없거나 잘못됐다. 평문으로 저장하지 않고 요청을 멈춘다."""


def _key() -> bytes:
    raw = settings.PII_ENCRYPTION_KEY
    if raw:
        try:
            key = base64.b64decode(raw, validate=True)
        except ValueError as e:
            raise CryptoConfigError("PII_ENCRYPTION_KEY는 base64여야 합니다") from e
        if len(key) != 32:
            raise CryptoConfigError("PII_ENCRYPTION_KEY는 32바이트여야 합니다")
        return key
    if settings.is_local_runtime:
        return hashlib.sha256(b"pii:" + settings.SECRET_KEY.encode()).digest()
    raise CryptoConfigError("PII_ENCRYPTION_KEY가 설정되지 않았습니다")


def encrypt_pii(value: str) -> str:
    nonce = os.urandom(_NONCE_BYTES)
    return _PREFIX + base64.b64encode(nonce + AESGCM(_key()).encrypt(nonce, value.encode(), None)).decode()


def decrypt_pii(token: str) -> str:
    if not token.startswith(_PREFIX):
        raise CryptoConfigError("알 수 없는 암호문 형식입니다")
    data = base64.b64decode(token[len(_PREFIX):])
    try:
        return AESGCM(_key()).decrypt(data[:_NONCE_BYTES], data[_NONCE_BYTES:], None).decode()
    except InvalidTag as e:
        raise CryptoConfigError("PII_ENCRYPTION_KEY가 저장된 값과 맞지 않습니다") from e
