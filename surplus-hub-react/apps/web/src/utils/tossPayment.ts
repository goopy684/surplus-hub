import type { PaymentMethod } from "@repo/core";

export interface TossRequest {
  clientKey: string;
  method: PaymentMethod;
  orderId: string;
  orderName: string;
  amount: number;
  successUrl: string;
  failUrl: string;
}

const VIRTUAL_ACCOUNT_VALID_HOURS = 72;

/**
 * 토스 결제창을 연다. 성공하면 successUrl로 이동하고, 승인은 서버 /payments/confirm이 한다.
 * SDK는 결제할 때만 필요하므로 여기서 불러온다.
 */
export const requestTossPayment = async ({
  clientKey, method, orderId, orderName, amount, successUrl, failUrl,
}: TossRequest): Promise<void> => {
  const { ANONYMOUS, loadTossPayments } = await import("@tosspayments/tosspayments-sdk");
  const payment = (await loadTossPayments(clientKey)).payment({ customerKey: ANONYMOUS });
  const common = { amount: { currency: "KRW" as const, value: amount }, orderId, orderName, successUrl, failUrl };
  if (method === "VIRTUAL_ACCOUNT") {
    await payment.requestPayment({
      ...common, method, virtualAccount: { validHours: VIRTUAL_ACCOUNT_VALID_HOURS },
    });
  } else if (method === "CARD") {
    await payment.requestPayment({ ...common, method });
  } else {
    await payment.requestPayment({ ...common, method });
  }
};

/** 구매자가 결제창을 닫은 것은 오류가 아니다. */
export const isUserCancel = (error: unknown): boolean =>
  (error as { code?: unknown } | null)?.code === "USER_CANCEL";

// failUrl의 message는 주소창으로 누구나 바꿀 수 있어 화면에 옮기지 않는다
const FAILURES: Record<string, string> = {
  PAY_PROCESS_CANCELED: "결제를 취소했습니다.",
  USER_CANCEL: "결제를 취소했습니다.",
  PAY_PROCESS_ABORTED: "결제가 중단되었습니다. 다시 시도해 주세요.",
  REJECT_CARD_COMPANY: "카드사에서 결제를 거절했습니다. 다른 결제수단을 이용해 주세요.",
};

export const tossFailureMessage = (code?: string | null): string =>
  FAILURES[code ?? ""] ?? "결제하지 못했습니다. 잠시 후 다시 시도해 주세요.";
