import logging
import os
import re
import warnings

from pydantic_settings import BaseSettings
from typing import List, Literal, Optional

_DEFAULT_SECRET = "changethis_secret_key_for_jwt"

# Known placeholder / weak secrets that must never be used outside local/test.
_INSECURE_SECRETS = {
    _DEFAULT_SECRET,
    "your-secret-key-change-this-in-production",
    "changethis",
    "secret",
    "CHANGE_ME",
}


def _is_insecure_secret(key: Optional[str]) -> bool:
    """True if SECRET_KEY is empty, a known placeholder, or too short to be safe."""
    if not key:
        return True
    k = key.strip()
    if k in _INSECURE_SECRETS:
        return True
    if k.startswith("changethis") or k.startswith("your-secret-key") or k.startswith("CHANGE_ME"):
        return True
    return len(k) < 32


class Settings(BaseSettings):
    PROJECT_NAME: str = "Surplus Hub API"
    API_V1_STR: str = "/api/v1"

    POSTGRES_SERVER: str = "db"
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_DB: str = "surplushub"
    DATABASE_URL: Optional[str] = None

    SECRET_KEY: str = _DEFAULT_SECRET
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30

    # Redis
    REDIS_URL: Optional[str] = None

    # CORS
    CORS_ORIGINS: List[str] = ["*"]

    # Clerk
    CLERK_PEM_PUBLIC_KEY: Optional[str] = None
    CLERK_JWKS_URL: Optional[str] = None

    # Server
    BASE_URL: str = "http://localhost:8000"
    # Public web app base URL — used to build password-reset links.
    FRONTEND_URL: str = "http://localhost:4000"
    RESET_TOKEN_EXPIRE_MINUTES: int = 30

    # Email (SMTP). Password-reset mail is delivered through these when APP_ENV
    # is non-local. If SMTP_HOST or EMAILS_FROM_EMAIL is unset the sender no-ops
    # with a warning — delivery stays disabled but boot is never blocked.
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_TLS: bool = True  # STARTTLS on SMTP_PORT; ignored when SMTP_PORT=465 (implicit TLS)
    EMAILS_FROM_EMAIL: Optional[str] = None
    EMAILS_FROM_NAME: str = "Surplus Hub"

    # Social auth (Google). Set the OAuth 2.0 Web client ID from Google Cloud
    # Console to enable "Sign in with Google". When unset, /auth/google returns 503.
    GOOGLE_CLIENT_ID: Optional[str] = None

    # S3 (or any S3-compatible storage, e.g. Cloudflare R2)
    AWS_ACCESS_KEY_ID: Optional[str] = None
    AWS_SECRET_ACCESS_KEY: Optional[str] = None
    AWS_S3_BUCKET_NAME: str = "surplus-hub-uploads"
    # S3-compatible endpoint (e.g. Cloudflare R2). None → AWS S3 default.
    AWS_S3_ENDPOINT_URL: Optional[str] = None
    AWS_S3_REGION: str = "ap-northeast-2"
    # Public base URL that serves uploaded objects (R2 r2.dev / custom domain / CDN).
    # Required when AWS_S3_ENDPOINT_URL is set: S3-compatible API endpoints aren't public.
    STORAGE_PUBLIC_BASE_URL: Optional[str] = None

    # Firebase
    FIREBASE_CREDENTIALS_PATH: Optional[str] = None

    # Expo push (optional — Expo accepts unauthenticated sends)
    EXPO_ACCESS_TOKEN: Optional[str] = None

    # 결제(PG)·세금계산서. sandbox는 외부 호출도 과금도 하지 않는다.
    # production 전환은 PG 가맹심사(SH-20) 후 TOSS_SECRET_KEY와 함께 설정한다.
    PG_MODE: str = "sandbox"  # sandbox | production
    # local/test 밖에서 sandbox 결제를 쓰려면 명시적으로 켜야 한다 (기본 503, fail-closed)
    ALLOW_SANDBOX_PAYMENTS: bool = False
    TOSS_SECRET_KEY: Optional[str] = None
    # 미설정이면 결제 웹훅은 503으로 닫힌다 (fail-closed)
    TOSS_WEBHOOK_SECRET: Optional[str] = None
    # sandbox | bolta. 실제 결제를 여는 동안 sandbox면 세금계산서를 발행할 수 없다 (가짜 승인번호 방지)
    TAX_INVOICE_PROVIDER: str = "sandbox"
    BOLTA_API_KEY: Optional[str] = None  # test_... | live_...
    BOLTA_WEBHOOK_SECRET: Optional[str] = None  # whsec_...
    # 세금계산서에 공급자로 적히는 플랫폼 사업자 정보
    PLATFORM_BUSINESS_NUMBER: Optional[str] = None  # 숫자 10자리
    PLATFORM_COMPANY_NAME: Optional[str] = None
    PLATFORM_REPRESENTATIVE: Optional[str] = None
    PLATFORM_ADDRESS: Optional[str] = None
    PLATFORM_INVOICE_EMAIL: Optional[str] = None
    # 결제창을 여는 공개 키. PG_MODE=production인데 비어 있으면 결제를 열지 않는다
    TOSS_CLIENT_KEY: Optional[str] = None
    # 지급대행 계약이 끝나고 보안 키를 받은 뒤 켠다. 꺼져 있으면 운영에서 정산 지급을 요청할 수 없다
    TOSS_PAYOUTS_ENABLED: bool = False
    # 국세청 사업자 상태조회 키(공공데이터포털의 "일반 인증키(Decoding)"). 없으면 체크섬만 확인한다
    NTS_API_KEY: Optional[str] = None
    # 구매자에게 여는 결제수단. 카드를 추가할 때는 CARD를 넣고 토스 상점관리자의 결제 UI도 함께 바꾼다
    PAYMENT_METHODS: List[Literal["TRANSFER", "VIRTUAL_ACCOUNT", "CARD"]] = ["TRANSFER", "VIRTUAL_ACCOUNT"]
    # 안전결제를 열 판매자의 회원 id. 비어 있으면 모두에게 연다. [0]이면 진행 중인 결제는 두고 새 결제만 멈춘다
    PAYMENT_SELLER_IDS: List[int] = []
    # 안전결제 한 건의 최대 금액(원). 0이면 제한하지 않는다
    PAYMENT_MAX_AMOUNT: int = 0
    # 기한이 지난 결제를 자동 구매확정하는 주기(분). 0이면 끈다
    AUTO_CONFIRM_INTERVAL_MINUTES: int = 10
    # 계좌번호 암호화 키(base64 32바이트). local/test 밖에서 비어 있으면 계좌 저장이 503으로 막힌다
    PII_ENCRYPTION_KEY: Optional[str] = None

    # AI Services
    APP_ENV: str = "local"  # local | dev | stage | prod
    AI_PROVIDER: str = "default"  # default | vertex | openrouter
    GOOGLE_AI_API_KEY: Optional[str] = None
    GOOGLE_CLOUD_PROJECT: Optional[str] = None
    GOOGLE_CLOUD_LOCATION: str = "asia-northeast3"
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_EMBEDDING_MODEL: str = "text-embedding-3-small"
    EMBEDDING_MODEL_NAME: str = "BAAI/bge-m3"
    EMBEDDING_DIMENSION: int = 1024

    # OpenRouter (OpenAI-compatible gateway) — Vision / LLM / Embedding.
    OPENROUTER_API_KEY: Optional[str] = None
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    OPENROUTER_VISION_MODEL: str = "google/gemini-2.5-flash-lite"
    OPENROUTER_DEFAULT_MODEL: str = "google/gemini-2.5-flash-lite"
    OPENROUTER_REASONING_MODEL: str = "google/gemini-2.5-flash"
    OPENROUTER_EMBEDDING_MODEL: str = "google/gemini-embedding-001"

    # Local LLM via Ollama (OpenAI-compatible) — used when APP_ENV=local.
    # See dev/research/local-llm-setup-guide.md.
    LOCAL_LLM_BASE_URL: str = "http://localhost:11434/v1"
    LOCAL_LLM_MODEL: str = "gemma4:12b"
    # Reasoning models (gemma4, qwen3) MUST disable "thinking" via Ollama's native
    # /api/chat, or they are slow and produce poor output (guide pitfall #1).
    LOCAL_LLM_THINK: bool = False
    LOCAL_LLM_TIMEOUT: int = 300
    # Local embedding model served by Ollama. Its output dimension must equal
    # EMBEDDING_DIMENSION / the DB vector column (bge-m3 = 1024). `ollama pull bge-m3`.
    LOCAL_EMBED_MODEL: str = "bge-m3"
    LOCAL_API_KEY: str = "ollama"  # dummy; Ollama requires no auth

    @property
    def is_local_runtime(self) -> bool:
        """개발자 PC·테스트인가. APP_ENV를 빠뜨리면 기본값 local로 배포되므로 Railway 변수도 본다."""
        on_railway = os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RAILWAY_ENVIRONMENT_NAME")
        return not on_railway and self.APP_ENV.lower() in ("local", "test")

    @property
    def payments_limited(self) -> bool:
        """일부 판매자나 금액에만 결제를 열었는가 (소액 파일럿)."""
        return bool(self.PAYMENT_SELLER_IDS) or self.PAYMENT_MAX_AMOUNT > 0

    def accepts_payment(self, seller_id: int, price: int) -> bool:
        """이 거래에 안전결제를 쓸 수 있는가."""
        return (
            self.payments_enabled and price > 0
            and (not self.PAYMENT_SELLER_IDS or seller_id in self.PAYMENT_SELLER_IDS)
            and (self.PAYMENT_MAX_AMOUNT <= 0 or price <= self.PAYMENT_MAX_AMOUNT)
        )

    @property
    def payments_enabled(self) -> bool:
        """구매자에게 결제를 열어도 되는가. sandbox는 local/test이거나 명시적으로 허용했을 때만 연다."""
        if self.PG_MODE == "sandbox":
            return self.is_local_runtime or self.ALLOW_SANDBOX_PAYMENTS
        # 웹훅 비밀 키가 없으면 가상계좌 입금을 알 수 없으므로 셋이 모두 있어야 연다
        return self.PG_MODE == "production" and bool(
            self.TOSS_SECRET_KEY and self.TOSS_CLIENT_KEY and self.TOSS_WEBHOOK_SECRET
        )

    @property
    def real_payments(self) -> bool:
        """실제 돈이 오가는가. 토스 테스트 키로 production 흐름을 시험할 때는 아니다."""
        return self.PG_MODE == "production" and not (self.TOSS_SECRET_KEY or "").startswith("test_")

    @property
    def bolta_ready(self) -> bool:
        return bool(
            self.BOLTA_API_KEY and re.fullmatch(r"\d{10}", self.PLATFORM_BUSINESS_NUMBER or "")
            and self.PLATFORM_COMPANY_NAME and self.PLATFORM_REPRESENTATIVE and self.PLATFORM_INVOICE_EMAIL
        )

    @property
    def toss_payouts_ready(self) -> bool:
        """지급대행을 부를 수 있는가. 웹훅 비밀 키가 요청 본문을 암호화하는 보안 키(16진수 64자)이기도 하다."""
        return self.TOSS_PAYOUTS_ENABLED and self.PG_MODE == "production" and bool(
            self.TOSS_SECRET_KEY and re.fullmatch(r"[0-9a-fA-F]{64}", self.TOSS_WEBHOOK_SECRET or "")
        )

    @property
    def use_vertex(self) -> bool:
        return self.AI_PROVIDER == "vertex"

    @property
    def use_openrouter(self) -> bool:
        """OpenRouter is explicit (AI_PROVIDER) or implied by an OpenRouter key.

        isinstance checks keep this False when settings is a MagicMock in tests.
        """
        provider = self.AI_PROVIDER
        if provider == "openrouter":
            return True
        key = self.OPENROUTER_API_KEY
        if isinstance(key, str) and key and provider not in ("local", "openai", "vertex"):
            return True
        openai_key = self.OPENAI_API_KEY
        return (
            isinstance(openai_key, str)
            and openai_key.startswith("sk-or-v1-")
            and provider not in ("local", "vertex")
        )

    @property
    def openrouter_api_key(self) -> Optional[str]:
        key = self.OPENROUTER_API_KEY
        if isinstance(key, str) and key:
            return key
        openai_key = self.OPENAI_API_KEY
        if isinstance(openai_key, str) and openai_key.startswith("sk-or-v1-"):
            return openai_key
        return None

    # Max upload
    MAX_UPLOAD_SIZE_MB: int = 10

    @property
    def use_local_embedding(self) -> bool:
        if self.use_vertex or Settings.use_openrouter.fget(self):
            return False
        return self.APP_ENV == "local"

    @property
    def use_local_llm(self) -> bool:
        """Use a local Ollama LLM for text generation when running locally."""
        if self.use_vertex or Settings.use_openrouter.fget(self):
            return False
        return self.APP_ENV == "local"

    class Config:
        case_sensitive = True
        env_file = ".env"
        extra = "ignore"

    def __init__(self, **data):
        super().__init__(**data)
        if not self.DATABASE_URL:
            self.DATABASE_URL = f"postgresql+psycopg2://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_SERVER}/{self.POSTGRES_DB}"
        elif self.DATABASE_URL.startswith("postgres://"):
            self.DATABASE_URL = self.DATABASE_URL.replace("postgres://", "postgresql+psycopg2://", 1)
        elif self.DATABASE_URL.startswith("postgresql://"):
            self.DATABASE_URL = self.DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)
        is_prod_like = self.APP_ENV.lower() not in ("local", "test")
        if is_prod_like:
            if _is_insecure_secret(self.SECRET_KEY):
                raise ValueError(
                    f"SECRET_KEY must be a strong, unique value (>= 32 chars, not a placeholder) "
                    f"when APP_ENV={self.APP_ENV}. "
                    'Generate one with: python -c "import secrets; print(secrets.token_urlsafe(48))"'
                )
            if any(str(o).strip() == "*" for o in self.CORS_ORIGINS):
                raise ValueError(
                    f"CORS_ORIGINS must be an explicit allow-list (no '*') when APP_ENV={self.APP_ENV}."
                )
        elif self.SECRET_KEY == _DEFAULT_SECRET:
            warnings.warn(
                "SECRET_KEY is using the default value. "
                "Set a strong random SECRET_KEY in .env for production.",
                stacklevel=2,
            )
        if self.APP_ENV != "local" and not self.use_vertex and not self.use_openrouter and not self.OPENAI_API_KEY:
            warnings.warn(
                f"APP_ENV={self.APP_ENV} requires OPENAI_API_KEY for embedding. "
                "Set OPENAI_API_KEY in .env or embedding will fail.",
                stacklevel=2,
            )
        if self.use_vertex and not self.GOOGLE_CLOUD_PROJECT:
            warnings.warn(
                "AI_PROVIDER=vertex requires GOOGLE_CLOUD_PROJECT. "
                "Set it in .env or Vertex AI calls will fail.",
                stacklevel=2,
            )

settings = Settings()
