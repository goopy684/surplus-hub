"use client";

import { useState, type FormEvent, type ReactNode } from "react";
import Link from "next/link";
import {
  PAYMENT_METHOD_LABELS,
  formatPaymentTime,
  formatWon,
  paymentActions,
  paymentGuide,
  paymentRole,
  paymentStatusLabel,
  paymentTimeline,
  useCancelPayment,
  useConfirmPurchase,
  useCurrentUser,
  useDeliverPayment,
  useOpenPaymentDispute,
  usePayment,
  usePaymentConfig,
  usePayoutAccount,
  useSetRefundAccount,
  useSimulateSandboxDeposit,
  type DeliveryType,
  type Payment,
  type PaymentRole,
} from "@repo/core";
import { AuthGate } from "../../../components/AuthGate";
import {
  BankAccountFields, CARD, EMPTY_ACCOUNT, ErrorText, FIELD, LABEL, Loading, Notice, PRIMARY_BUTTON, PaymentPage, Row,
  SECONDARY_BUTTON, SandboxBadge, isAccountComplete,
} from "../../../components/payments/ui";
import { apiErrorDetail } from "../../../utils/apiError";

type Panel = "deliver" | "cancel" | "dispute" | "refundAccount";

function VirtualAccountCard({ payment }: { payment: Payment }) {
  const [copied, setCopied] = useState(false);
  const account = payment.virtualAccount;
  if (!account || payment.status !== "WAITING_DEPOSIT") return null;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(account.accountNumber);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };
  return (
    <section className={CARD}>
      <h2 className="text-base font-bold text-foreground">입금할 계좌</h2>
      <dl className="mt-2">
        <Row label={account.bankName}><span className="tabular text-base font-bold">{account.accountNumber}</span></Row>
        <Row label="입금 금액"><span className="num font-bold">{formatWon(payment.amount)}</span></Row>
        {account.dueAt && <Row label="입금 기한">{formatPaymentTime(account.dueAt)}까지</Row>}
      </dl>
      <button type="button" onClick={() => void copy()} className={`${SECONDARY_BUTTON} mt-3`}>
        {copied ? "복사했습니다" : "계좌번호 복사"}
      </button>
    </section>
  );
}

function Timeline({ payment, role }: { payment: Payment; role: PaymentRole | null }) {
  return (
    <ol className="mt-4 space-y-3">
      {paymentTimeline(payment, role).map((step) => (
        <li key={step.label} className="flex items-center gap-3 text-sm">
          <span
            aria-hidden="true"
            className={`h-2.5 w-2.5 shrink-0 rounded-full ${step.done ? "bg-primary" : "border-[1.5px] border-line bg-surface"}`}
          />
          <span className={step.done ? "font-semibold text-foreground" : "text-muted-foreground"}>
            {step.label}
            {!step.done && <span className="sr-only"> (아직)</span>}
          </span>
          {step.at && <span className="ml-auto text-xs tabular text-muted-foreground">{formatPaymentTime(step.at)}</span>}
        </li>
      ))}
    </ol>
  );
}

function PanelCard({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className={CARD} aria-label={title}>
      <h2 className="text-base font-bold text-foreground">{title}</h2>
      <div className="mt-3 space-y-4">{children}</div>
    </section>
  );
}

const DELIVERY_OPTIONS: { value: DeliveryType; label: string }[] = [
  { value: "DIRECT", label: "직거래로 전달" },
  { value: "DELIVERY", label: "택배·화물로 발송" },
];

function PaymentView({ payment, viewerId }: { payment: Payment; viewerId?: string }) {
  const role = paymentRole(payment, viewerId);
  const actions = paymentActions(payment, role);
  const { data: config } = usePaymentConfig();
  const cancel = useCancelPayment();
  const deliver = useDeliverPayment();
  const purchase = useConfirmPurchase();
  const dispute = useOpenPaymentDispute();
  const refund = useSetRefundAccount();
  const deposit = useSimulateSandboxDeposit();

  const [panel, setPanel] = useState<Panel | null>(null);
  const [error, setError] = useState<string>();
  const [reason, setReason] = useState("");
  const [account, setAccount] = useState(EMPTY_ACCOUNT);
  const busy = [cancel, deliver, purchase, dispute, refund, deposit].some((m) => m.isPending);

  const open = (next: Panel) => {
    setError(undefined);
    setReason("");
    setPanel(panel === next ? null : next);
  };
  const run = async (action: () => Promise<unknown>, next: Panel | null = null) => {
    setError(undefined);
    try {
      await action();
      setPanel(next);
      setReason("");
      setAccount(EMPTY_ACCOUNT);
    } catch (e) {
      setError(apiErrorDetail(e) ?? "처리하지 못했습니다. 잠시 후 다시 시도해 주세요.");
    }
  };
  const submit = (action: () => Promise<unknown>, next?: Panel) => (event: FormEvent) => {
    event.preventDefault();
    void run(action, next);
  };

  // 입금된 가상계좌를 환불하려면 돌려받을 계좌가 먼저 있어야 한다
  const needsRefundAccount = actions.refundAccount && !payment.refundAccountRegistered;
  const startCancel = () => open(actions.cancelRefunds && needsRefundAccount ? "refundAccount" : "cancel");
  const net = payment.amount - payment.commissionAmount;

  return (
    <>
      <section className={CARD}>
        <p className="text-xs font-semibold text-muted-foreground">{payment.materialTitle}</p>
        <h2 className="mt-1 text-[22px] font-extrabold tracking-[-0.6px] text-foreground">
          {paymentStatusLabel(payment.status, role)}
        </h2>
        <p className="mt-2 text-sm leading-relaxed text-muted-foreground">{paymentGuide(payment.status, role)}</p>
        {payment.status === "DELIVERED" && payment.autoConfirmDueAt && (
          <p className="mt-2 text-sm text-foreground">
            <strong className="font-bold">{formatPaymentTime(payment.autoConfirmDueAt)}</strong>에 자동으로 구매확정됩니다.
          </p>
        )}
        {payment.status === "DISPUTED" && payment.disputeReason && (
          <p className="mt-3 whitespace-pre-wrap rounded-field bg-field px-3 py-2.5 text-sm text-foreground">
            신고 내용: {payment.disputeReason}
          </p>
        )}
        <Timeline payment={payment} role={role} />
      </section>

      <VirtualAccountCard payment={payment} />
      {role === "seller" && <PayoutAccountNotice />}

      <section className={CARD}>
        <h2 className="text-base font-bold text-foreground">결제 정보</h2>
        <dl className="mt-2">
          {role !== "seller" && <Row label="판매자">{payment.sellerName || "알 수 없음"}</Row>}
          {role !== "buyer" && <Row label="구매자">{payment.buyerName || "알 수 없음"}</Row>}
          {payment.method && <Row label="결제수단">{PAYMENT_METHOD_LABELS[payment.method]}</Row>}
          <Row label="결제 금액"><span className="num font-bold">{formatWon(payment.amount)}</span></Row>
          {role === "seller" && (
            <>
              <Row label={`중개 수수료 (${payment.commissionRate}%)`}>
                <span className="num">{formatWon(payment.commissionAmount)}</span>
              </Row>
              <Row label="정산 금액"><span className="num font-bold">{formatWon(net)}</span></Row>
            </>
          )}
          {payment.refundAccountRegistered && role === "buyer" && <Row label="환불 계좌">등록함</Row>}
        </dl>
      </section>

      {config?.mode === "sandbox" && config.enabled && <SandboxBadge />}

      {panel === "deliver" && (
        <PanelCard title="어떻게 전달했나요?">
          {DELIVERY_OPTIONS.map(({ value, label }) => (
            <button
              key={value}
              type="button"
              disabled={busy}
              onClick={() => void run(() => deliver.mutateAsync({ id: payment.id, deliveryType: value }))}
              className={SECONDARY_BUTTON}
            >
              {label}
            </button>
          ))}
        </PanelCard>
      )}

      {panel === "refundAccount" && (
        <PanelCard title="환불받을 계좌">
          <form
            onSubmit={submit(
              () => refund.mutateAsync({ id: payment.id, ...account }),
              actions.cancelRefunds ? "cancel" : undefined
            )}
            className="space-y-4"
          >
            <p className="text-sm text-muted-foreground">가상계좌로 결제한 금액은 이 계좌로 돌려드립니다.</p>
            <BankAccountFields value={account} onChange={setAccount} />
            <button type="submit" disabled={busy || !isAccountComplete(account)} className={SECONDARY_BUTTON}>
              환불 계좌 저장
            </button>
          </form>
        </PanelCard>
      )}

      {panel === "cancel" && (
        <PanelCard title={actions.cancelRefunds ? "결제를 취소하고 환불받을까요?" : "결제를 취소할까요?"}>
          <p className="text-sm text-muted-foreground">
            {actions.cancelRefunds
              ? `${formatWon(payment.amount)}을 환불하고 거래를 취소합니다. 되돌릴 수 없습니다.`
              : "입금 전이라 환불할 금액은 없습니다. 취소한 뒤 다시 결제할 수 있습니다."}
          </p>
          <button
            type="button"
            disabled={busy}
            onClick={() => void run(() => cancel.mutateAsync({ orderId: payment.orderId, reason: "구매자 취소" }))}
            className={`${SECONDARY_BUTTON} text-destructive`}
          >
            {actions.cancelRefunds ? "취소하고 환불받기" : "결제 취소"}
          </button>
        </PanelCard>
      )}

      {panel === "dispute" && (
        <PanelCard title="어떤 문제가 있나요?">
          <form
            onSubmit={submit(
              () => dispute.mutateAsync({ id: payment.id, reason: reason.trim() }),
              needsRefundAccount ? "refundAccount" : undefined
            )}
            className="space-y-4"
          >
            <label className={LABEL}>
              문제 내용
              <textarea
                required
                rows={4}
                maxLength={1000}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="예: 받은 수량이 다르거나 파손된 자재가 있습니다."
                className={`${FIELD} resize-none font-normal`}
              />
            </label>
            <p className="text-sm text-muted-foreground">
              신고하면 운영팀이 확인할 때까지 대금 지급과 자동 구매확정을 멈춥니다. 상대방에게도 알려드립니다.
            </p>
            <button type="submit" disabled={busy || !reason.trim()} className={SECONDARY_BUTTON}>
              문제 신고하기
            </button>
          </form>
        </PanelCard>
      )}

      <ErrorText>{error}</ErrorText>

      <div className="space-y-2">
        {actions.pay && (
          <Link href={`/payments/checkout/${payment.transactionId}`} className={PRIMARY_BUTTON}>
            결제하기
          </Link>
        )}
        {actions.confirmPurchase && (
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              if (window.confirm("구매확정하면 판매자에게 대금을 지급하며 되돌릴 수 없습니다. 확정할까요?")) {
                void run(() => purchase.mutateAsync(payment.id));
              }
            }}
            className={PRIMARY_BUTTON}
          >
            구매확정
          </button>
        )}
        {actions.deliver && (
          <button type="button" disabled={busy} aria-expanded={panel === "deliver"} onClick={() => open("deliver")} className={PRIMARY_BUTTON}>
            전달 완료
          </button>
        )}
        {config?.enabled && config.mode === "sandbox" && role === "buyer" && payment.status === "WAITING_DEPOSIT" && (
          <button type="button" disabled={busy} onClick={() => void run(() => deposit.mutateAsync(payment.id))} className={SECONDARY_BUTTON}>
            입금된 것으로 처리 (테스트)
          </button>
        )}
        {actions.dispute && (
          <button type="button" disabled={busy} aria-expanded={panel === "dispute"} onClick={() => open("dispute")} className={SECONDARY_BUTTON}>
            문제 신고
          </button>
        )}
        {actions.refundAccount && (
          <button type="button" disabled={busy} aria-expanded={panel === "refundAccount"} onClick={() => open("refundAccount")} className={SECONDARY_BUTTON}>
            {payment.refundAccountRegistered ? "환불 계좌 변경" : "환불 계좌 등록"}
          </button>
        )}
        {actions.cancel && (
          <button type="button" disabled={busy} aria-expanded={panel === "cancel"} onClick={startCancel} className={SECONDARY_BUTTON}>
            {actions.cancelRefunds ? "취소·환불" : "결제 취소"}
          </button>
        )}
        <p className="pt-2 text-center text-xs text-muted-foreground">
          <Link href="/refund-policy" className="underline underline-offset-2 hover:text-foreground">
            취소·환불 정책
          </Link>
        </p>
      </div>
    </>
  );
}

/** 계좌가 없으면 정산이 멈추므로 판매자에게 등록을 안내한다. */
function PayoutAccountNotice() {
  const { data, isSuccess } = usePayoutAccount();
  if (!isSuccess || data) return null;
  return (
    <section className={CARD}>
      <h2 className="text-base font-bold text-foreground">정산 계좌를 등록해 주세요</h2>
      <p className="mt-1 text-sm text-muted-foreground">등록해야 구매확정 뒤 대금을 받을 수 있습니다.</p>
      <Link href="/profile/payout" className={`${SECONDARY_BUTTON} mt-3`}>
        정산 계좌 등록
      </Link>
    </section>
  );
}

function PaymentDetail({ id }: { id: number }) {
  const { data: payment, isLoading, refetch } = usePayment(id);
  const { data: me } = useCurrentUser();
  if (isLoading) return <Loading />;
  if (!payment) {
    return (
      <Notice
        title="결제를 불러오지 못했습니다."
        action={
          <button type="button" onClick={() => void refetch()} className={SECONDARY_BUTTON}>
            다시 시도
          </button>
        }
      />
    );
  }
  return <PaymentView payment={payment} viewerId={me?.id} />;
}

export default function PaymentDetailPage({ params }: { params: { id: string } }) {
  return (
    <AuthGate title="결제 내역은 로그인 후 이용 가능합니다">
      <PaymentPage title="결제 상세">
        <PaymentDetail id={Number(params.id) || 0} />
      </PaymentPage>
    </AuthGate>
  );
}
