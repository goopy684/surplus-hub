import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import * as core from "@repo/core";
import type { Payment } from "@repo/core";
import CheckoutPage from "../payments/checkout/[transactionId]/page";
import PaymentFailPage from "../payments/checkout/[transactionId]/fail/page";
import PaymentDetailPage from "../payments/[id]/page";
import PaymentSuccessPage from "../payments/success/page";
import AppReturnPage from "../payments/app/return/page";
import PayoutAccountPage from "../profile/payout/page";
import { requestTossPayment } from "../../utils/tossPayment";

const HOOKS = [
  "useCancelPayment", "useConfirmPayment", "useConfirmPurchase", "useCurrentUser", "useDeliverPayment",
  "useOpenPaymentDispute", "usePayment", "usePaymentConfig", "usePayoutAccount", "usePreparePayment", "useSellerInfo",
  "useSavePayoutAccount", "useSetRefundAccount", "useSimulateSandboxDeposit", "useTransactionDetail",
] as const;
type Hook = (typeof HOOKS)[number];

jest.mock("@repo/core", () => ({
  ...jest.requireActual("@repo/core"),
  ...Object.fromEntries(
    [
      "useCancelPayment", "useConfirmPayment", "useConfirmPurchase", "useCurrentUser", "useDeliverPayment",
      "useOpenPaymentDispute", "usePayment", "usePaymentConfig", "usePayoutAccount", "usePreparePayment", "useSellerInfo",
      "useSavePayoutAccount", "useSetRefundAccount", "useSimulateSandboxDeposit", "useTransactionDetail",
    ].map((name) => [name, jest.fn()])
  ),
}));
const router = { push: jest.fn(), replace: jest.fn(), back: jest.fn() };
jest.mock("next/navigation", () => ({ useRouter: () => router }));
jest.mock("../../components/AuthGate", () => ({ AuthGate: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
jest.mock("../../utils/tossPayment", () => ({
  ...jest.requireActual("../../utils/tossPayment"),
  requestTossPayment: jest.fn(),
}));

const mocked = core as unknown as Record<Hook, jest.Mock>;
const query = (data: unknown) => ({ data, isLoading: false, isError: false, isSuccess: true, refetch: jest.fn() });
const mutation = () => ({ mutateAsync: jest.fn().mockResolvedValue({ id: 5 }), isPending: false });

const CONFIG = {
  enabled: true, mode: "sandbox", clientKey: null, methods: ["TRANSFER", "VIRTUAL_ACCOUNT"],
  directAutoConfirmDays: 3, deliveryAutoConfirmDays: 7,
};
const TX = {
  id: "9", materialId: "3", materialTitle: "H빔", sellerId: "2", sellerName: "반월철강", buyerId: "1", price: 10_000,
  quantity: 2, status: "CONFIRMED", createdAt: "",
};
const SELLER = { registered: true, businessType: "INDIVIDUAL" };
const PAYMENT = {
  id: 5, transactionId: 9, buyerId: 1, sellerId: 2, orderId: "SH-9-abc", amount: 10_000, commissionRate: 3.5,
  commissionAmount: 350, status: "ESCROW_HELD", method: "TRANSFER", virtualAccount: null, refundAccountRegistered: false,
  materialTitle: "H빔", paidAt: "2026-12-31T00:00:00Z",
} as unknown as Payment;

const checkout = () => render(<CheckoutPage params={{ transactionId: "9" }} />);
const detail = (over: Partial<Payment> = {}, viewer = "1") => {
  mocked.useCurrentUser.mockReturnValue(query({ id: viewer }));
  mocked.usePayment.mockReturnValue(query({ ...PAYMENT, ...over }));
  return render(<PaymentDetailPage params={{ id: "5" }} />);
};
const button = (name: string | RegExp) => screen.getByRole("button", { name });
const fillAccount = () => {
  fireEvent.change(screen.getByLabelText("은행"), { target: { value: "88" } });
  fireEvent.change(screen.getByLabelText("계좌번호"), { target: { value: "110-123-456789" } });
  fireEvent.change(screen.getByLabelText("예금주"), { target: { value: "김구매" } });
};

beforeEach(() => {
  jest.clearAllMocks();
  for (const hook of HOOKS) mocked[hook].mockReturnValue(mutation());
  mocked.useCurrentUser.mockReturnValue(query({ id: "1" }));
  mocked.usePaymentConfig.mockReturnValue(query(CONFIG));
  mocked.useTransactionDetail.mockReturnValue(query(TX));
  mocked.useSellerInfo.mockReturnValue(query(SELLER));
  mocked.usePayoutAccount.mockReturnValue(query({ bankName: "신한은행" }));
  window.confirm = jest.fn(() => true);
});

describe("결제 화면", () => {
  it("테스트 결제는 고른 수단으로 승인하고 상세로 이동한다", async () => {
    const prepare = mutation();
    prepare.mutateAsync.mockResolvedValue(PAYMENT);
    const confirm = mutation();
    mocked.usePreparePayment.mockReturnValue(prepare);
    mocked.useConfirmPayment.mockReturnValue(confirm);
    checkout();
    expect(screen.getByText(/실제로 돈이 빠져나가지 않습니다/)).toBeInTheDocument();
    expect(screen.getByText(/통신판매중개자/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /가상계좌/ }));
    fireEvent.click(button("10,000원 결제하기"));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/payments/5"));
    expect(prepare.mutateAsync).toHaveBeenCalledWith({ transactionId: 9, amount: 10_000 });
    expect(confirm.mutateAsync).toHaveBeenCalledWith({
      orderId: "SH-9-abc", amount: 10_000, paymentKey: expect.stringMatching(/^sandbox-vbank-/),
    });
    expect(requestTossPayment).not.toHaveBeenCalled();
  });

  it("실결제는 승인하지 않고 토스 결제창만 연다", async () => {
    const prepare = mutation();
    prepare.mutateAsync.mockResolvedValue(PAYMENT);
    const confirm = mutation();
    mocked.usePreparePayment.mockReturnValue(prepare);
    mocked.useConfirmPayment.mockReturnValue(confirm);
    mocked.usePaymentConfig.mockReturnValue(query({ ...CONFIG, mode: "production", clientKey: "live_ck" }));
    checkout();
    expect(screen.queryByText(/테스트 결제/)).not.toBeInTheDocument();
    fireEvent.click(button("10,000원 결제하기"));
    await waitFor(() =>
      expect(requestTossPayment).toHaveBeenCalledWith({
        clientKey: "live_ck", method: "TRANSFER", orderId: "SH-9-abc", orderName: "H빔", amount: 10_000,
        successUrl: "http://localhost/payments/success", failUrl: "http://localhost/payments/checkout/9/fail",
      })
    );
    expect(confirm.mutateAsync).not.toHaveBeenCalled();
  });

  it("결제창을 닫은 것은 오류로 보이지 않고 서버 거절 사유는 보여준다", async () => {
    const prepare = mutation();
    mocked.usePreparePayment.mockReturnValue(prepare);
    prepare.mutateAsync.mockRejectedValueOnce({ code: "USER_CANCEL" });
    checkout();
    fireEvent.click(button("10,000원 결제하기"));
    await waitFor(() => expect(button("10,000원 결제하기")).toBeEnabled());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    prepare.mutateAsync.mockRejectedValueOnce({ response: { data: { detail: "이미 진행 중인 결제가 있습니다" } } });
    fireEvent.click(button("10,000원 결제하기"));
    expect(await screen.findByRole("alert")).toHaveTextContent("이미 진행 중인 결제가 있습니다");
  });

  it.each([
    ["결제가 닫힘", () => mocked.usePaymentConfig.mockReturnValue(query({ ...CONFIG, enabled: false })), /준비하고 있습니다/],
    ["파일럿 대상이 아님", () => mocked.useTransactionDetail.mockReturnValue(query({ ...TX, paymentAvailable: false })), /준비하고 있습니다/],
    ["판매자 확인 전", () => mocked.useTransactionDetail.mockReturnValue(query({ ...TX, status: "PENDING" })), /판매자의 확인/],
    ["취소된 거래", () => mocked.useTransactionDetail.mockReturnValue(query({ ...TX, status: "CANCELLED" })), /결제할 수 없는/],
    ["판매자 미등록", () => mocked.useSellerInfo.mockReturnValue(query({ registered: false })), /정산 정보 등록을 기다리고/],
    ["구매자가 아님", () => mocked.useCurrentUser.mockReturnValue(query({ id: "2" })), /구매자만/],
    [
      "이미 결제함",
      () => mocked.useTransactionDetail.mockReturnValue(query({ ...TX, payment: { id: 5, status: "ESCROW_HELD" } })),
      /이미 결제한/,
    ],
  ])("%s이면 결제 버튼 없이 이유를 알려준다", (_name, arrange, message) => {
    arrange();
    checkout();
    expect(screen.getByText(message)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /결제하기/ })).not.toBeInTheDocument();
  });
});

describe("결제 완료·실패 페이지", () => {
  const params = { orderId: "SH-9-abc", paymentKey: "pk", amount: "10000" };

  it("한 번만 승인을 요청하고 상세로 이동한다", async () => {
    const confirm = mutation();
    mocked.useConfirmPayment.mockReturnValue(confirm);
    const { rerender } = render(<PaymentSuccessPage searchParams={params} />);
    rerender(<PaymentSuccessPage searchParams={params} />);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/payments/5"));
    expect(confirm.mutateAsync).toHaveBeenCalledTimes(1);
    expect(confirm.mutateAsync).toHaveBeenCalledWith({ orderId: "SH-9-abc", paymentKey: "pk", amount: 10_000 });
  });

  it("승인에 실패하면 다시 확인할 수 있다", async () => {
    const confirm = mutation();
    confirm.mutateAsync.mockRejectedValueOnce(new Error("network"));
    mocked.useConfirmPayment.mockReturnValue(confirm);
    render(<PaymentSuccessPage searchParams={params} />);
    fireEvent.click(await screen.findByRole("button", { name: "다시 확인하기" }));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/payments/5"));
  });

  it("주소의 금액이 잘못되면 승인을 요청하지 않는다", async () => {
    const confirm = mutation();
    mocked.useConfirmPayment.mockReturnValue(confirm);
    render(<PaymentSuccessPage searchParams={{ ...params, amount: "1e9x" }} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("결제 정보가 올바르지 않습니다");
    expect(confirm.mutateAsync).not.toHaveBeenCalled();
  });

  it("실패 페이지는 주소에 담긴 문구를 화면에 옮기지 않는다", () => {
    const searchParams = { code: "PAY_PROCESS_CANCELED", message: "아래 계좌로 입금하세요" };
    render(<PaymentFailPage params={{ transactionId: "9" }} searchParams={searchParams} />);
    expect(screen.getByText("결제를 취소했습니다.")).toBeInTheDocument();
    expect(screen.queryByText(/계좌로 입금/)).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "다시 결제하기" })).toHaveAttribute("href", "/payments/checkout/9");
  });

  it("앱 복귀 주소는 항상 앱 스킴이다", () => {
    render(<AppReturnPage searchParams={params} />);
    expect(screen.getByRole("link", { name: "자투리 앱 열기" })).toHaveAttribute(
      "href", "surplushub://payments/return?orderId=SH-9-abc&paymentKey=pk&amount=10000"
    );
  });
});

describe("결제 상세", () => {
  it("구매자는 입금할 계좌를 보고 테스트 입금을 할 수 있다", async () => {
    const deposit = mutation();
    mocked.useSimulateSandboxDeposit.mockReturnValue(deposit);
    detail({
      status: "WAITING_DEPOSIT", method: "VIRTUAL_ACCOUNT",
      virtualAccount: { bankName: "우리은행", accountNumber: "00012345678901", dueAt: "2027-01-02T15:00:00Z" },
    });
    expect(screen.getByText("00012345678901")).toBeInTheDocument();
    expect(screen.getByText(/1월 3일 00:00까지/)).toBeInTheDocument();
    await act(async () => void fireEvent.click(button(/입금된 것으로 처리/)));
    expect(deposit.mutateAsync).toHaveBeenCalledWith(5);
  });

  it("구매확정은 한 번 더 확인하고 요청한다", async () => {
    const purchase = mutation();
    mocked.useConfirmPurchase.mockReturnValue(purchase);
    detail({ status: "DELIVERED", autoConfirmDueAt: "2027-01-03T00:00:00Z" });
    (window.confirm as jest.Mock).mockReturnValueOnce(false);
    fireEvent.click(button("구매확정"));
    expect(purchase.mutateAsync).not.toHaveBeenCalled();
    await act(async () => void fireEvent.click(button("구매확정")));
    expect(purchase.mutateAsync).toHaveBeenCalledWith(5);
  });

  it("판매자는 전달 방법을 골라 전달 완료하고 수수료를 뺀 금액을 본다", async () => {
    const deliver = mutation();
    mocked.useDeliverPayment.mockReturnValue(deliver);
    detail({}, "2");
    expect(screen.getByText("9,650원")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "취소·환불" })).not.toBeInTheDocument();
    fireEvent.click(button("전달 완료"));
    await act(async () => void fireEvent.click(button("택배·화물로 발송")));
    expect(deliver.mutateAsync).toHaveBeenCalledWith({ id: 5, deliveryType: "DELIVERY" });
  });

  it("정산 계좌가 없는 판매자에게 등록을 안내한다", () => {
    mocked.usePayoutAccount.mockReturnValue(query(null));
    detail({}, "2");
    expect(screen.getByRole("link", { name: "정산 계좌 등록" })).toHaveAttribute("href", "/profile/payout");
  });

  it("정산 계좌 화면은 판매자가 할 일을 알려준다", () => {
    mocked.useSavePayoutAccount.mockReturnValue(mutation());
    const account = { bankName: "신한은행", accountLast4: "6789", holderName: "김판매", businessType: "INDIVIDUAL", phone: "" };
    const show = (over: object) => {
      mocked.usePayoutAccount.mockReturnValue(query({ ...account, ...over }));
      return render(<PayoutAccountPage />);
    };
    const { unmount } = show({ providerStatus: "APPROVAL_REQUIRED" });
    expect(screen.getByText("본인인증 필요")).toBeInTheDocument();
    expect(screen.getByText(/본인인증을 마치면/)).toBeInTheDocument();
    unmount();
    show({ providerStatus: null });
    expect(screen.queryByText("정산 상태")).not.toBeInTheDocument();
  });

  it("입금된 가상계좌는 환불 계좌를 받은 뒤에 취소한다", async () => {
    const refund = mutation();
    const cancel = mutation();
    mocked.useSetRefundAccount.mockReturnValue(refund);
    mocked.useCancelPayment.mockReturnValue(cancel);
    detail({ method: "VIRTUAL_ACCOUNT" });
    fireEvent.click(button("취소·환불"));
    expect(button("환불 계좌 저장")).toBeDisabled();
    fillAccount();
    await act(async () => void fireEvent.click(button("환불 계좌 저장")));
    expect(refund.mutateAsync).toHaveBeenCalledWith({
      id: 5, bankCode: "88", accountNumber: "110-123-456789", holderName: "김구매",
    });
    await act(async () => void fireEvent.click(button("취소하고 환불받기")));
    expect(cancel.mutateAsync).toHaveBeenCalledWith({ orderId: "SH-9-abc", reason: "구매자 취소" });
  });

  it("문제 신고는 내용을 써야 보낼 수 있다", async () => {
    const dispute = mutation();
    dispute.mutateAsync.mockRejectedValueOnce({ response: { data: { detail: "현재 상태에서는 처리할 수 없습니다" } } });
    mocked.useOpenPaymentDispute.mockReturnValue(dispute);
    detail({ status: "DELIVERED" });
    fireEvent.click(button("문제 신고"));
    expect(button("문제 신고하기")).toBeDisabled();
    fireEvent.change(screen.getByLabelText("문제 내용"), { target: { value: " 수량이 부족합니다 " } });
    await act(async () => void fireEvent.click(button("문제 신고하기")));
    expect(dispute.mutateAsync).toHaveBeenCalledWith({ id: 5, reason: "수량이 부족합니다" });
    expect(screen.getByRole("alert")).toHaveTextContent("현재 상태에서는 처리할 수 없습니다");
  });
});
