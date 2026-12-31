"use client";

import Link from "next/link";
import { Notice, PRIMARY_BUTTON, PaymentPage } from "../../../../../components/payments/ui";
import { tossFailureMessage } from "../../../../../utils/tossPayment";

export default function PaymentFailPage({
  params,
  searchParams,
}: {
  params: { transactionId: string };
  searchParams: { code?: string };
}) {
  return (
    <PaymentPage title="안전결제">
      <Notice
        title={tossFailureMessage(searchParams.code)}
        action={
          <Link href={`/payments/checkout/${Number(params.transactionId) || 0}`} replace className={PRIMARY_BUTTON}>
            다시 결제하기
          </Link>
        }
      >
        결제된 금액은 없습니다.
      </Notice>
    </PaymentPage>
  );
}
