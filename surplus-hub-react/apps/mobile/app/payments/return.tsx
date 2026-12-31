import { useCallback, useEffect, useRef, useState } from "react";
import { ScrollView, Text } from "react-native";
import { useLocalSearchParams, useRouter } from "expo-router";
import { useConfirmPayment } from "@repo/core";
import { Button, Loading, Notice, apiErrorDetail } from "../../components/payments/ui";

/** 결제창에서 앱으로 돌아오는 주소. 서버에 승인을 요청하며, 같은 결제는 한 번만 승인된다. */
export default function PaymentReturnScreen() {
  const router = useRouter();
  const { orderId, paymentKey, amount, code } = useLocalSearchParams<{
    orderId?: string; paymentKey?: string; amount?: string; code?: string;
  }>();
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
    if (code || started.current) return;
    started.current = true;
    void run();
  }, [code, run]);

  const toList = <Button label="거래 내역 보기" onPress={() => router.replace("/payments")} />;
  return (
    <ScrollView className="flex-1 bg-canvas" contentContainerStyle={{ padding: 16, gap: 12, flexGrow: 1 }}>
      {code ? (
        <Notice
          title={code === "USER_CANCEL" || code === "PAY_PROCESS_CANCELED" ? "결제를 취소했습니다." : "결제하지 못했습니다."}
          body="결제된 금액은 없습니다."
        >
          {toList}
        </Notice>
      ) : error ? (
        <Notice title="결제를 완료하지 못했습니다." body={error}>
          <Button variant="primary" label="다시 확인하기" onPress={() => void run()} />
          {toList}
        </Notice>
      ) : (
        <>
          <Loading />
          <Text className="text-center text-sm text-ink-2">결제를 확인하고 있습니다. 화면을 닫지 마세요.</Text>
        </>
      )}
    </ScrollView>
  );
}
