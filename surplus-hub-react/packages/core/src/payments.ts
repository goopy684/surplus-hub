// 안전결제 화면이 웹과 앱에서 똑같이 동작하도록 상태 문구와 가능한 동작을 한 곳에 둔다.
// 허용 조건은 서버 app/services/payment_service.py가 최종 판단하고, 여기서는 버튼을 보일지만 정한다.
import type {
  Payment,
  PaymentConfig,
  PaymentMethod,
  PaymentStatus,
  PayoutAccount,
  SellerBusinessType,
  SellerInfo,
  SettlementStatus,
  Transaction,
} from "./types";

// 토스 기관 코드. 서버 app/core/banks.py와 같아야 한다 (payments.test.ts가 비교한다).
export const BANKS = [
  { code: "06", name: "KB국민은행" },
  { code: "88", name: "신한은행" },
  { code: "20", name: "우리은행" },
  { code: "81", name: "하나은행" },
  { code: "11", name: "NH농협은행" },
  { code: "03", name: "IBK기업은행" },
  { code: "90", name: "카카오뱅크" },
  { code: "92", name: "토스뱅크" },
  { code: "89", name: "케이뱅크" },
  { code: "12", name: "단위농협(지역농축협)" },
  { code: "45", name: "새마을금고" },
  { code: "48", name: "신협" },
  { code: "71", name: "우체국예금보험" },
  { code: "23", name: "SC제일은행" },
  { code: "27", name: "씨티은행" },
  { code: "02", name: "한국산업은행" },
  { code: "07", name: "Sh수협은행" },
  { code: "30", name: "수협중앙회" },
  { code: "31", name: "iM뱅크(대구)" },
  { code: "32", name: "부산은행" },
  { code: "39", name: "경남은행" },
  { code: "34", name: "광주은행" },
  { code: "37", name: "전북은행" },
  { code: "35", name: "제주은행" },
  { code: "50", name: "저축은행중앙회" },
  { code: "64", name: "산림조합" },
] as const;

export const PAYMENT_METHOD_LABELS: Record<PaymentMethod | "OTHER", string> = {
  TRANSFER: "계좌이체",
  VIRTUAL_ACCOUNT: "가상계좌",
  CARD: "카드",
  OTHER: "기타",
};

export const PAYMENT_METHOD_HINTS: Record<PaymentMethod, string> = {
  TRANSFER: "내 계좌에서 바로 이체합니다.",
  VIRTUAL_ACCOUNT: "발급된 계좌로 기한 안에 입금합니다.",
  CARD: "신용·체크카드로 결제합니다.",
};

export const PAYMENT_STATUS_LABELS: Record<PaymentStatus, string> = {
  PENDING: "결제 전",
  WAITING_DEPOSIT: "입금 대기",
  ESCROW_HELD: "결제 완료",
  DELIVERED: "전달 완료",
  CONFIRMED: "구매확정",
  SETTLED: "정산 완료",
  DISPUTED: "문제 확인 중",
  CANCELLED: "결제 취소",
  REFUNDED: "환불",
};

export const SETTLEMENT_STATUS_LABELS: Record<SettlementStatus, string> = {
  PENDING: "지급 대기",
  PAYING: "지급 중",
  COMPLETED: "지급 완료",
  FAILED: "지급 실패",
};

export const BUSINESS_TYPE_LABELS: Record<SellerBusinessType, string> = {
  INDIVIDUAL: "개인",
  INDIVIDUAL_BUSINESS: "개인사업자",
  CORPORATE: "법인사업자",
};

export interface PayoutAccountState {
  label: string;
  /** 판매자가 할 일이 있을 때만 있다 */
  guide?: string;
}

/** 정산금을 받을 수 있는 계좌인지 판매자에게 알려줄 말. 지급대행을 켜기 전에는 알릴 것이 없다. */
export const payoutAccountState = ({
  providerStatus,
  providerError,
}: Pick<PayoutAccount, "providerStatus" | "providerError">): PayoutAccountState | null => {
  if (providerError) {
    return { label: "계좌 확인 실패", guide: `${providerError} 입력한 정보를 확인하고 다시 저장해 주세요.` };
  }
  switch (providerStatus) {
    case "APPROVED":
    case "PARTIALLY_APPROVED":
      return { label: "정산 가능" };
    case "APPROVAL_REQUIRED":
      return {
        label: "본인인증 필요",
        guide: "토스페이먼츠가 휴대전화로 보낸 안내에 따라 본인인증을 마치면 정산금을 받을 수 있습니다.",
      };
    case "KYC_REQUIRED":
      return {
        label: "고객확인 필요",
        guide: "토스페이먼츠가 보낸 안내에 따라 고객확인을 마치면 정산금을 받을 수 있습니다.",
      };
    default:
      return null;
  }
};

/** 전자상거래법 제20조에 따라 결제 전에 보여줄 사업자 판매자 정보 */
export const sellerInfoRows = (info: SellerInfo): { label: string; value: string }[] =>
  [
    { label: "판매자 유형", value: info.businessType && BUSINESS_TYPE_LABELS[info.businessType] },
    { label: "상호", value: info.companyName },
    { label: "대표자", value: info.representativeName },
    { label: "사업자등록번호", value: info.businessNumber && formatBusinessNumber(info.businessNumber) },
    { label: "주소", value: info.businessAddress },
    { label: "전화번호", value: info.phone },
  ].filter((row): row is { label: string; value: string } => !!row.value);

export const formatBusinessNumber = (value: string): string => value.replace(/^(\d{3})(\d{2})(\d{5})$/, "$1-$2-$3");

export type PaymentRole = "buyer" | "seller";

export const paymentRole = (
  payment: Pick<Payment, "buyerId" | "sellerId">,
  viewerId?: string | number | null
): PaymentRole | null => {
  const id = String(viewerId ?? "");
  if (id && id === String(payment.buyerId)) return "buyer";
  if (id && id === String(payment.sellerId)) return "seller";
  return null;
};

/** 구매자에게 정산 단계는 의미가 없으므로 구매확정으로 보여준다. */
export const paymentStatusLabel = (status: PaymentStatus, role?: PaymentRole | null): string =>
  PAYMENT_STATUS_LABELS[status === "SETTLED" && role !== "seller" ? "CONFIRMED" : status] ?? status;

const BUYER_GUIDE: Record<PaymentStatus, string> = {
  PENDING: "아직 결제하지 않았습니다.",
  WAITING_DEPOSIT: "아래 계좌로 기한 안에 입금하면 결제가 완료됩니다.",
  ESCROW_HELD: "판매자가 자재를 전달하면 알려드립니다. 구매확정 전까지 판매자에게 대금을 지급하지 않습니다.",
  DELIVERED: "자재를 확인한 뒤 구매확정을 눌러 주세요. 문제가 있으면 구매확정 전에 신고해 주세요.",
  CONFIRMED: "구매가 확정되어 거래가 끝났습니다.",
  SETTLED: "구매가 확정되어 거래가 끝났습니다.",
  DISPUTED: "운영팀이 확인하고 있습니다. 확인이 끝날 때까지 판매자에게 대금을 지급하지 않습니다.",
  CANCELLED: "결제가 취소되었습니다.",
  REFUNDED: "환불을 접수했습니다. 입금까지 결제수단에 따라 며칠 걸릴 수 있습니다.",
};

const SELLER_GUIDE: Record<PaymentStatus, string> = {
  PENDING: "구매자가 아직 결제하지 않았습니다.",
  WAITING_DEPOSIT: "구매자의 입금을 기다리고 있습니다. 입금이 확인된 뒤 자재를 전달해 주세요.",
  ESCROW_HELD: "결제가 확인되었습니다. 자재를 전달한 뒤 전달 완료를 눌러 주세요.",
  DELIVERED: "구매자의 확인을 기다리고 있습니다. 기한이 지나면 자동으로 구매확정됩니다.",
  CONFIRMED: "구매가 확정되었습니다. 다음 정산에 포함됩니다.",
  SETTLED: "정산 계좌로 대금을 지급했습니다.",
  DISPUTED: "운영팀이 확인하고 있습니다. 확인이 끝날 때까지 정산을 멈춥니다.",
  CANCELLED: "결제가 취소되었습니다.",
  REFUNDED: "구매자에게 환불했습니다.",
};

export const paymentGuide = (status: PaymentStatus, role: PaymentRole | null): string =>
  (role === "seller" ? SELLER_GUIDE : BUYER_GUIDE)[status] ?? "";

export interface PaymentActions {
  /** 결제 화면으로 이동해 결제한다 */
  pay: boolean;
  cancel: boolean;
  /** 취소하면 대금이 환불된다 (입금 전 취소와 문구가 다르다) */
  cancelRefunds: boolean;
  deliver: boolean;
  confirmPurchase: boolean;
  dispute: boolean;
  refundAccount: boolean;
}

export const paymentActions = (payment: Payment, role: PaymentRole | null): PaymentActions => {
  const { status } = payment;
  const buyer = role === "buyer";
  const heldOrDelivered = status === "ESCROW_HELD" || status === "DELIVERED";
  return {
    pay: buyer && status === "PENDING",
    cancel: buyer && (status === "PENDING" || status === "WAITING_DEPOSIT" || status === "ESCROW_HELD"),
    cancelRefunds: status === "ESCROW_HELD",
    deliver: role === "seller" && status === "ESCROW_HELD",
    confirmPurchase: buyer && status === "DELIVERED",
    dispute: role !== null && heldOrDelivered,
    refundAccount: buyer && payment.method === "VIRTUAL_ACCOUNT" && (heldOrDelivered || status === "DISPUTED"),
  };
};

/** 돈이 걸려 있어 결제 밖에서 완료하거나 취소할 수 없는 상태 */
export const isPaymentInProgress = (status?: PaymentStatus): boolean =>
  status === "WAITING_DEPOSIT" || status === "ESCROW_HELD" || status === "DELIVERED" || status === "DISPUTED";

/** 거래 카드에 "결제하기"를 보일 수 있는가 */
export const canCheckout = (tx: Transaction, config?: PaymentConfig): boolean =>
  !!config?.enabled &&
  tx.paymentAvailable !== false &&
  tx.status === "CONFIRMED" &&
  tx.price > 0 &&
  (!tx.payment || tx.payment.status === "PENDING" || tx.payment.status === "CANCELLED");

/** 판매 내역에서 정산 계좌 등록을 권할 것인가. 일부에게만 열었으면 안전결제를 쓸 수 있는 판매가 있을 때만 권한다. */
export const needsPayoutAccount = (config: PaymentConfig | undefined, sales: Transaction[]): boolean =>
  !!config?.enabled && (!config.limited || sales.some((tx) => tx.paymentAvailable));

/** 토스 orderName은 최대 100자 */
export const paymentOrderName = (payment: Pick<Payment, "materialTitle" | "transactionId">): string =>
  (payment.materialTitle || `자재 거래 #${payment.transactionId}`).slice(0, 100);

/** 테스트 결제 키. 접두어로 서버가 결제수단을 고른다 (app/services/pg_provider.py). */
export const sandboxPaymentKey = (method: PaymentMethod): string => {
  const prefix = method === "VIRTUAL_ACCOUNT" ? "sandbox-vbank" : "sandbox-transfer";
  return `${prefix}-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
};

export interface PaymentTimelineStep {
  label: string;
  at: string | null;
  done: boolean;
}

/** 정상 진행 단계. 취소·환불·신고는 마지막 줄로 붙인다. */
export const paymentTimeline = (payment: Payment, role: PaymentRole | null): PaymentTimelineStep[] => {
  const steps: PaymentTimelineStep[] = [
    { label: "결제", at: payment.paidAt, done: !!payment.paidAt },
    { label: "자재 전달", at: payment.deliveredAt, done: !!payment.deliveredAt },
    { label: "구매확정", at: payment.confirmedAt, done: !!payment.confirmedAt },
  ];
  if (role === "seller") steps.push({ label: "정산", at: payment.settledAt, done: payment.status === "SETTLED" });
  if (payment.status === "CANCELLED" || payment.status === "REFUNDED") {
    return [
      ...steps.filter((step) => step.done),
      { label: paymentStatusLabel(payment.status), at: payment.cancelledAt, done: true },
    ];
  }
  return steps;
};

const KST_DATE_TIME = new Intl.DateTimeFormat("ko-KR", {
  timeZone: "Asia/Seoul", month: "long", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

/** 입금 기한·자동확정 시각은 기기 시간대와 무관하게 한국 시간으로 보여준다. */
export const formatPaymentTime = (value?: string | null): string => {
  const date = value ? new Date(value) : null;
  return date && Number.isFinite(date.getTime()) ? KST_DATE_TIME.format(date) : "";
};

export const formatWon = (value: number): string => `${value.toLocaleString("ko-KR")}원`;

export const isValidAccountNumber = (value: string): boolean => /^\d{7,14}$/.test(value.replace(/[-\s]/g, ""));
export const isValidPhone = (value: string): boolean => /^0\d{8,10}$/.test(value.replace(/[-\s]/g, ""));
