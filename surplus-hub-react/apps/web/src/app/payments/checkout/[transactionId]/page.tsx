"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  BROKER_NOTICE,
  PAYMENT_METHOD_HINTS,
  PAYMENT_METHOD_LABELS,
  formatWon,
  isPaymentInProgress,
  paymentOrderName,
  sandboxPaymentKey,
  sellerInfoRows,
  useConfirmPayment,
  useCurrentUser,
  usePaymentConfig,
  usePreparePayment,
  useSellerInfo,
  useTransactionDetail,
  type PaymentConfig,
  type PaymentMethod,
  type SellerInfo,
  type Transaction,
} from "@repo/core";
import { AuthGate } from "../../../../components/AuthGate";
import {
  CARD, ErrorText, Loading, Notice, PRIMARY_BUTTON, PaymentPage, Row, SECONDARY_BUTTON, SandboxBadge,
} from "../../../../components/payments/ui";
import { apiErrorDetail } from "../../../../utils/apiError";
import { isUserCancel, requestTossPayment } from "../../../../utils/tossPayment";

const TITLE = "안전결제";

function CheckoutForm({ tx, config, seller }: { tx: Transaction; config: PaymentConfig; seller: SellerInfo }) {
  const router = useRouter();
  const prepare = usePreparePayment();
  const confirm = useConfirmPayment();
  const [method, setMethod] = useState<PaymentMethod | undefined>(config.methods[0]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  const pay = async () => {
    if (!method) return;
    setBusy(true);
    setError(undefined);
    try {
      const payment = await prepare.mutateAsync({ transactionId: Number(tx.id), amount: tx.price });
      if (config.mode === "production" && config.clientKey) {
        await requestTossPayment({
          clientKey: config.clientKey,
          method,
          orderId: payment.orderId,
          orderName: paymentOrderName(payment),
          amount: payment.amount,
          successUrl: `${window.location.origin}/payments/success`,
          failUrl: `${window.location.origin}/payments/checkout/${tx.id}/fail`,
        });
      } else {
        const paid = await confirm.mutateAsync({
          orderId: payment.orderId, paymentKey: sandboxPaymentKey(method), amount: payment.amount,
        });
        router.replace(`/payments/${paid.id}`);
        return;
      }
    } catch (e) {
      if (!isUserCancel(e)) setError(apiErrorDetail(e) ?? "결제를 시작하지 못했습니다. 잠시 후 다시 시도해 주세요.");
    }
    setBusy(false);
  };

  return (
    <>
      <section className={CARD}>
        <h2 className="text-base font-bold text-foreground">{tx.materialTitle || `자재 #${tx.materialId}`}</h2>
        <dl className="mt-3">
          <Row label="판매자">{tx.sellerName || "알 수 없음"}</Row>
          {tx.quantity !== undefined && <Row label="수량"><span className="tabular">{tx.quantity}</span></Row>}
          <Row label="결제 금액"><span className="num text-lg font-bold">{formatWon(tx.price)}</span></Row>
        </dl>
      </section>

      <section className={CARD}>
        <h2 className="text-base font-bold text-foreground">판매자 정보</h2>
        <dl className="mt-2">
          {sellerInfoRows(seller).map(({ label, value }) => <Row key={label} label={label}>{value}</Row>)}
        </dl>
        {seller.businessType === "INDIVIDUAL" && (
          <p className="mt-2 text-xs leading-relaxed text-muted-foreground">
            사업자가 아닌 개인 판매자와의 거래에는 전자상거래법의 청약철회 규정이 적용되지 않을 수 있습니다.
          </p>
        )}
      </section>

      <fieldset className={CARD}>
        <legend className="sr-only">결제수단</legend>
        <p aria-hidden="true" className="text-base font-bold text-foreground">결제수단</p>
        <div className="mt-3 space-y-2">
          {config.methods.map((value) => (
            <label
              key={value}
              className={`flex min-h-[60px] cursor-pointer items-center gap-3 rounded-field border-[1.5px] px-4 py-3 focus-within:ring-2 focus-within:ring-ring ${
                method === value ? "border-primary bg-accent" : "border-line bg-surface"
              }`}
            >
              <input
                type="radio"
                name="method"
                value={value}
                checked={method === value}
                onChange={() => setMethod(value)}
                className="h-5 w-5 accent-primary"
              />
              <span>
                <span className="block text-[15px] font-semibold text-foreground">{PAYMENT_METHOD_LABELS[value]}</span>
                <span className="block text-xs text-muted-foreground">{PAYMENT_METHOD_HINTS[value]}</span>
              </span>
            </label>
          ))}
        </div>
      </fieldset>

      <section className={`${CARD} space-y-2 text-sm leading-relaxed text-muted-foreground`}>
        <p>구매확정 전까지 판매자에게 대금을 지급하지 않습니다.</p>
        <p>
          판매자가 전달을 완료하면 직거래는 {config.directAutoConfirmDays}일, 택배·화물은 {config.deliveryAutoConfirmDays}일
          뒤 자동으로 구매확정됩니다. 문제가 있으면 그 전에 신고해 주세요.
        </p>
        <p>
          {BROKER_NOTICE}{" "}
          <Link href="/refund-policy" className="font-semibold text-foreground underline underline-offset-2">
            취소·환불 정책
          </Link>
        </p>
      </section>

      {config.mode === "sandbox" && <SandboxBadge />}
      <ErrorText>{error}</ErrorText>
      <button type="button" onClick={() => void pay()} disabled={busy || !method} className={PRIMARY_BUTTON}>
        {busy ? "처리 중..." : `${formatWon(tx.price)} 결제하기`}
      </button>
    </>
  );
}

function CheckoutContent({ transactionId }: { transactionId: number }) {
  const tx = useTransactionDetail(transactionId);
  const config = usePaymentConfig();
  const { data: me } = useCurrentUser();
  const isBuyer = !!me && me.id === tx.data?.buyerId;
  const seller = useSellerInfo(isBuyer ? transactionId : 0);

  if (tx.isLoading || config.isLoading || seller.isLoading) return <Loading />;
  if (!tx.data || !config.data || seller.isError) {
    return (
      <Notice
        title="결제 정보를 불러오지 못했습니다."
        action={
          <button
            type="button"
            onClick={() => {
              void tx.refetch();
              void config.refetch();
              void seller.refetch();
            }}
            className={SECONDARY_BUTTON}
          >
            다시 시도
          </button>
        }
      />
    );
  }

  const { payment, paymentAvailable, status, price } = tx.data;
  const backToList = <Link href="/profile/purchases" className={SECONDARY_BUTTON}>구매 내역 보기</Link>;
  if (me && !isBuyer) return <Notice title="구매자만 결제할 수 있습니다." />;
  if (payment && (isPaymentInProgress(payment.status) || ["CONFIRMED", "SETTLED"].includes(payment.status))) {
    return (
      <Notice
        title="이미 결제한 거래입니다."
        action={<Link href={`/payments/${payment.id}`} className={PRIMARY_BUTTON}>결제 상세 보기</Link>}
      />
    );
  }
  if (!config.data.enabled || paymentAvailable === false) return <Notice title="안전결제를 준비하고 있습니다." action={backToList} />;
  if (status === "PENDING") {
    return <Notice title="판매자의 확인을 기다리고 있습니다." action={backToList}>판매자가 거래를 확인하면 결제할 수 있습니다.</Notice>;
  }
  if (status !== "CONFIRMED" || price <= 0) return <Notice title="결제할 수 없는 거래입니다." action={backToList} />;
  if (!seller.data) return <Loading />;
  if (!seller.data.registered) {
    return (
      <Notice title="판매자의 정산 정보 등록을 기다리고 있습니다." action={backToList}>
        판매자가 등록을 마치면 결제할 수 있습니다. 채팅으로 등록을 요청해 주세요.
      </Notice>
    );
  }
  return <CheckoutForm tx={tx.data} config={config.data} seller={seller.data} />;
}

export default function CheckoutPage({ params }: { params: { transactionId: string } }) {
  return (
    <AuthGate title="결제는 로그인 후 이용 가능합니다">
      <PaymentPage title={TITLE}>
        <CheckoutContent transactionId={Number(params.transactionId) || 0} />
      </PaymentPage>
    </AuthGate>
  );
}
