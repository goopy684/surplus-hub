"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { PAYMENT_METHOD_LABELS, formatWon, usePaymentConfig, type PaymentMethod } from "@repo/core";
import { Loading, Notice, PRIMARY_BUTTON } from "../../../../components/payments/ui";
import { isUserCancel, requestTossPayment } from "../../../../utils/tossPayment";

type Query = { amount?: string; method?: string; name?: string };

const isMethod = (value?: string): value is PaymentMethod => value === "TRANSFER" || value === "VIRTUAL_ACCOUNT" || value === "CARD";

/**
 * 모바일 앱이 여는 결제창 연결 페이지. 로그인 없이 결제창만 띄운다.
 * 승인은 로그인한 앱이 서버에 요청하므로, 이 주소를 고쳐 열어도 서버의 주문·금액 검사를 통과하지 못한다.
 */
export default function AppPaymentPage({ params, searchParams }: { params: { orderId: string }; searchParams: Query }) {
  const { data: config, isLoading } = usePaymentConfig();
  const [error, setError] = useState(false);
  const started = useRef(false);

  const orderId = decodeURIComponent(params.orderId);
  const amount = Number(searchParams.amount);
  const { method, name } = searchParams;
  const clientKey = config?.enabled && config.mode === "production" ? config.clientKey : null;
  const ready =
    !!clientKey && isMethod(method) && config!.methods.includes(method) &&
    /^[A-Za-z0-9_=-]{6,64}$/.test(orderId) && Number.isSafeInteger(amount) && amount > 0;

  const start = useCallback(async () => {
    if (!ready || !clientKey || !isMethod(method)) return;
    setError(false);
    const returnUrl = `${window.location.origin}/payments/app/return`;
    try {
      await requestTossPayment({
        clientKey, method, orderId, amount,
        orderName: (name || "자재 거래").slice(0, 100),
        successUrl: returnUrl,
        failUrl: returnUrl,
      });
    } catch (e) {
      if (isUserCancel(e)) window.location.replace(`${returnUrl}?code=USER_CANCEL`);
      else setError(true);
    }
  }, [amount, clientKey, method, name, orderId, ready]);

  useEffect(() => {
    if (!ready || started.current) return;
    started.current = true;
    void start();
  }, [ready, start]);

  return (
    <div className="mx-auto max-w-lg px-4 py-10">
      {isLoading || (ready && !error) ? (
        <>
          <Loading />
          <p className="text-center text-sm text-muted-foreground">결제창을 여는 중입니다.</p>
        </>
      ) : ready ? (
        <Notice
          title="결제창을 열지 못했습니다."
          action={
            <button type="button" onClick={() => void start()} className={PRIMARY_BUTTON}>
              {isMethod(method) ? `${PAYMENT_METHOD_LABELS[method]}로 ${formatWon(amount)} 결제하기` : "다시 시도"}
            </button>
          }
        />
      ) : (
        <Notice title="결제할 수 없습니다.">앱으로 돌아가 다시 시도해 주세요.</Notice>
      )}
    </div>
  );
}
