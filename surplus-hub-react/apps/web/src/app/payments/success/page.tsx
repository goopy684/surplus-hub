"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useConfirmPayment } from "@repo/core";
import { AuthGate } from "../../../components/AuthGate";
import { Loading, Notice, PRIMARY_BUTTON, PaymentPage, SECONDARY_BUTTON } from "../../../components/payments/ui";
import { apiErrorDetail } from "../../../utils/apiError";

type Query = { orderId?: string; paymentKey?: string; amount?: string };

/** 토스 결제창에서 돌아온 뒤 서버에 승인을 요청한다. 같은 요청을 다시 보내도 한 번만 승인된다. */
function ConfirmPayment({ orderId, paymentKey, amount }: Query) {
  const router = useRouter();
  const { mutateAsync: confirm } = useConfirmPayment();
  const [error, setError] = useState<string>();
  const started = useRef(false);

  const run = useCallback(async () => {
    setError(undefined);
    const value = Number(amount);
    if (!orderId || !paymentKey || !Number.isSafeInteger(value) || value <= 0) {
      setError("결제 정보가 올바르지 않습니다.");
      return;
    }
    try {
      const payment = await confirm({ orderId, paymentKey, amount: value });
      router.replace(`/payments/${payment.id}`);
    } catch (e) {
      setError(apiErrorDetail(e) ?? "결제를 확인하지 못했습니다. 다시 시도해 주세요.");
    }
  }, [amount, confirm, orderId, paymentKey, router]);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    void run();
  }, [run]);

  if (!error) {
    return (
      <>
        <Loading />
        <p className="text-center text-sm text-muted-foreground">결제를 확인하고 있습니다. 화면을 닫지 마세요.</p>
      </>
    );
  }
  return (
    <Notice
      title="결제를 완료하지 못했습니다."
      action={
        <div className="space-y-2">
          <button type="button" onClick={() => void run()} className={PRIMARY_BUTTON}>
            다시 확인하기
          </button>
          <Link href="/profile/purchases" className={SECONDARY_BUTTON}>
            구매 내역 보기
          </Link>
        </div>
      }
    >
      <span role="alert">{error}</span>
    </Notice>
  );
}

export default function PaymentSuccessPage({ searchParams }: { searchParams: Query }) {
  return (
    <AuthGate title="결제는 로그인 후 이용 가능합니다">
      <PaymentPage title="안전결제">
        <ConfirmPayment {...searchParams} />
      </PaymentPage>
    </AuthGate>
  );
}
