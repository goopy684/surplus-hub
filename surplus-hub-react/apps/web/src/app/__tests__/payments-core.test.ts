import { readFileSync } from "fs";
import { join } from "path";
import {
  BANKS,
  canCheckout,
  isPaymentInProgress,
  needsPayoutAccount,
  paymentActions,
  paymentRole,
  paymentStatusLabel,
  paymentTimeline,
  payoutAccountState,
  resolveNotificationTarget,
  sandboxPaymentKey,
  sellerInfoRows,
  type Payment,
  type PaymentConfig,
  type PaymentStatus,
  type Transaction,
} from "@repo/core";

const payment = (over: Partial<Payment> = {}): Payment => ({
  id: 5, transactionId: 9, buyerId: 1, sellerId: 2, orderId: "SH-9-abc", amount: 10_000, commissionRate: 3.5,
  commissionAmount: 350, pgProvider: "tosspayments", status: "ESCROW_HELD", method: "TRANSFER", virtualAccount: null,
  refundAccountRegistered: false, materialTitle: "H빔", buyerName: "김구매", sellerName: "반월철강", deliveryType: null,
  disputeReason: null, settlementId: null, paidAt: "2026-12-31T00:00:00Z", deliveredAt: null, autoConfirmDueAt: null,
  confirmedAt: null, settledAt: null, cancelledAt: null, createdAt: null, ...over,
});

const allowed = (status: PaymentStatus, role: "buyer" | "seller", over: Partial<Payment> = {}) =>
  Object.entries(paymentActions(payment({ status, ...over }), role))
    .filter(([name, on]) => on && name !== "cancelRefunds")
    .map(([name]) => name)
    .sort();

describe("안전결제 공용 규칙", () => {
  it("은행 목록이 서버와 같다", () => {
    const source = readFileSync(join(__dirname, "../../../../../../surplus-hub-api-v3/app/core/banks.py"), "utf8");
    const server = [...source.matchAll(/"(\d{2})": "([^"]+)"/g)].map(([, code, name]) => ({ code, name }));
    expect(server.length).toBeGreaterThan(20);
    expect([...BANKS]).toEqual(server);
  });

  it("상태와 역할마다 서버가 받아 주는 동작만 보인다", () => {
    expect(allowed("PENDING", "buyer")).toEqual(["cancel", "pay"]);
    expect(allowed("WAITING_DEPOSIT", "buyer")).toEqual(["cancel"]);
    expect(allowed("ESCROW_HELD", "buyer")).toEqual(["cancel", "dispute"]);
    expect(allowed("ESCROW_HELD", "seller")).toEqual(["deliver", "dispute"]);
    expect(allowed("DELIVERED", "buyer")).toEqual(["confirmPurchase", "dispute"]);
    expect(allowed("DELIVERED", "seller")).toEqual(["dispute"]);
    expect(allowed("DELIVERED", "buyer", { method: "VIRTUAL_ACCOUNT" })).toEqual(["confirmPurchase", "dispute", "refundAccount"]);
    expect(allowed("DISPUTED", "buyer", { method: "VIRTUAL_ACCOUNT" })).toEqual(["refundAccount"]);
    for (const status of ["CONFIRMED", "SETTLED", "CANCELLED", "REFUNDED"] as const) {
      expect(allowed(status, "buyer", { method: "VIRTUAL_ACCOUNT" })).toEqual([]);
      expect(allowed(status, "seller")).toEqual([]);
    }
  });

  it("정산 계좌 상태와 판매자가 할 일을 알려준다", () => {
    expect(payoutAccountState({})).toBeNull();
    expect(payoutAccountState({ providerStatus: null, providerError: null })).toBeNull();
    for (const providerStatus of ["APPROVED", "PARTIALLY_APPROVED"] as const) {
      expect(payoutAccountState({ providerStatus })).toEqual({ label: "정산 가능" });
    }
    expect(payoutAccountState({ providerStatus: "APPROVAL_REQUIRED" })?.guide).toContain("본인인증");
    expect(payoutAccountState({ providerStatus: "KYC_REQUIRED" })?.guide).toContain("고객확인");
    // 예전 상태가 남아 있어도 실패를 먼저 알린다
    expect(payoutAccountState({ providerStatus: "APPROVED", providerError: "예금주가 다릅니다." })).toEqual({
      label: "계좌 확인 실패", guide: "예금주가 다릅니다. 입력한 정보를 확인하고 다시 저장해 주세요.",
    });
  });

  it("거래 당사자가 아니면 아무 동작도 없다", () => {
    expect(paymentRole(payment(), "1")).toBe("buyer");
    expect(paymentRole(payment(), 2)).toBe("seller");
    expect(paymentRole(payment(), "3")).toBeNull();
    expect(paymentRole(payment(), undefined)).toBeNull();
    expect(Object.values(paymentActions(payment({ status: "DELIVERED" }), null)).some(Boolean)).toBe(false);
  });

  it("일부에게만 열었으면 안전결제를 쓸 수 있는 판매자에게만 계좌 등록을 권한다", () => {
    const sale = (paymentAvailable: boolean) => [{ paymentAvailable }] as Transaction[];
    const open = { enabled: true, limited: false } as PaymentConfig;
    expect(needsPayoutAccount(open, [])).toBe(true);
    expect(needsPayoutAccount({ ...open, limited: true }, sale(true))).toBe(true);
    expect(needsPayoutAccount({ ...open, limited: true }, sale(false))).toBe(false);
    expect(needsPayoutAccount({ ...open, enabled: false }, sale(true))).toBe(false);
    expect(needsPayoutAccount(undefined, sale(true))).toBe(false);
  });

  it("결제가 닫혀 있거나 돈이 걸려 있으면 결제하기를 보이지 않는다", () => {
    const on = { enabled: true } as PaymentConfig;
    const tx = (over: Partial<Transaction> = {}) => ({ status: "CONFIRMED", price: 100, ...over }) as Transaction;
    expect(canCheckout(tx(), on)).toBe(true);
    expect(canCheckout(tx({ payment: { id: 1, status: "CANCELLED" } }), on)).toBe(true);
    expect(canCheckout(tx({ payment: { id: 1, status: "PENDING" } }), on)).toBe(true);
    expect(canCheckout(tx(), undefined)).toBe(false);
    expect(canCheckout(tx(), { enabled: false } as PaymentConfig)).toBe(false);
    expect(canCheckout(tx({ paymentAvailable: false }), on)).toBe(false);
    expect(canCheckout(tx({ status: "PENDING" }), on)).toBe(false);
    expect(canCheckout(tx({ price: 0 }), on)).toBe(false);
    expect(canCheckout(tx({ payment: { id: 1, status: "WAITING_DEPOSIT" } }), on)).toBe(false);
    expect(isPaymentInProgress("PENDING")).toBe(false);
    expect(isPaymentInProgress("DISPUTED")).toBe(true);
  });

  it("구매자에게는 정산 단계를 구매확정으로 보여준다", () => {
    expect(paymentStatusLabel("SETTLED", "buyer")).toBe("구매확정");
    expect(paymentStatusLabel("SETTLED", "seller")).toBe("정산 완료");
    expect(paymentTimeline(payment(), "buyer").map((s) => s.label)).toEqual(["결제", "자재 전달", "구매확정"]);
    expect(paymentTimeline(payment({ status: "REFUNDED", cancelledAt: "x" }), "buyer").map((s) => s.label)).toEqual(["결제", "환불"]);
  });

  it("개인 판매자는 유형만, 사업자는 표시 의무 항목을 모두 보여준다", () => {
    const base = { registered: true, companyName: null, representativeName: null, businessNumber: null, businessAddress: null, phone: null };
    expect(sellerInfoRows({ ...base, businessType: "INDIVIDUAL" })).toEqual([{ label: "판매자 유형", value: "개인" }]);
    const rows = sellerInfoRows({
      registered: true, businessType: "CORPORATE", companyName: "반월철강", representativeName: "김판매",
      businessNumber: "1208800767", businessAddress: "안산시", phone: "0311234567",
    });
    expect(rows).toHaveLength(6);
    expect(rows).toContainEqual({ label: "사업자등록번호", value: "120-88-00767" });
  });

  it("테스트 결제 키 접두어가 서버와 맞는다", () => {
    expect(sandboxPaymentKey("VIRTUAL_ACCOUNT")).toMatch(/^sandbox-vbank-/);
    expect(sandboxPaymentKey("TRANSFER")).toMatch(/^sandbox-transfer-/);
  });

  it("결제 알림을 결제 화면으로 연결한다", () => {
    expect(resolveNotificationTarget({ referenceType: "payment", referenceId: 5 })).toEqual({ kind: "payment", id: "5" });
    expect(resolveNotificationTarget({ referenceType: "transaction", referenceId: 9 })).toEqual({ kind: "checkout", id: "9" });
    expect(resolveNotificationTarget({ referenceType: "settlement", referenceId: 3 })).toEqual({ kind: "payoutAccount", id: "3" });
  });
});
