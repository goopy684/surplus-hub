"use client";

import { useEffect, useMemo } from "react";
import { Notice, PRIMARY_BUTTON } from "../../../../components/payments/ui";

type Query = { orderId?: string; paymentKey?: string; amount?: string; code?: string };

/** 결제창이 끝난 뒤 앱으로 돌려보낸다. 앱 주소는 고정이라 다른 곳으로 보낼 수 없다. */
export default function AppPaymentReturnPage({ searchParams }: { searchParams: Query }) {
  const { orderId, paymentKey, amount, code } = searchParams;
  const href = useMemo(() => {
    const query: Record<string, string> =
      paymentKey && orderId && amount ? { orderId, paymentKey, amount } : { code: code || "UNKNOWN" };
    return `surplushub://payments/return?${new URLSearchParams(query).toString()}`;
  }, [amount, code, orderId, paymentKey]);

  useEffect(() => {
    window.location.replace(href);
  }, [href]);

  return (
    <div className="mx-auto max-w-lg px-4 py-10">
      <Notice title="앱으로 돌아가 주세요." action={<a href={href} className={PRIMARY_BUTTON}>자투리 앱 열기</a>}>
        앱이 자동으로 열리지 않으면 아래 버튼을 눌러 주세요.
      </Notice>
    </div>
  );
}
