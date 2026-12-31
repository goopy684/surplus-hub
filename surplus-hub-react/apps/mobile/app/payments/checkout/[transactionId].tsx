import { useState } from "react";
import { Alert, Platform, ScrollView, Text, TouchableOpacity, View } from "react-native";
import { useLocalSearchParams, useRouter } from "expo-router";
import * as Linking from "expo-linking";
import * as WebBrowser from "expo-web-browser";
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
  type Payment,
  type PaymentConfig,
  type PaymentMethod,
  type SellerInfo,
  type Transaction,
} from "@repo/core";
import { Button, Card, CardTitle, Loading, Notice, Row, SandboxBadge, apiErrorDetail } from "../../../components/payments/ui";

const RETURN_URL = "surplushub://payments/return";
const WEB_URL = (process.env.EXPO_PUBLIC_WEB_URL || "").replace(/\/+$/, "");

/** 토스 결제창은 웹 페이지라 인증 브라우저로 연다. 승인은 돌아온 뒤 앱이 요청한다. */
const paymentPageUrl = (payment: Payment, method: PaymentMethod): string => {
  const query = new URLSearchParams({ amount: String(payment.amount), method, name: paymentOrderName(payment) });
  return `${WEB_URL}/payments/app/${encodeURIComponent(payment.orderId)}?${query.toString()}`;
};

function CheckoutForm({ tx, config, seller }: { tx: Transaction; config: PaymentConfig; seller: SellerInfo }) {
  const router = useRouter();
  const prepare = usePreparePayment();
  const confirm = useConfirmPayment();
  const [method, setMethod] = useState<PaymentMethod | undefined>(config.methods[0]);
  const [busy, setBusy] = useState(false);

  const pay = async () => {
    if (!method || busy) return;
    if (config.mode === "production" && !WEB_URL) {
      Alert.alert("결제할 수 없습니다", "이 앱 버전에서는 결제할 수 없습니다. 자투리 웹에서 결제해 주세요.");
      return;
    }
    setBusy(true);
    try {
      const payment = await prepare.mutateAsync({ transactionId: Number(tx.id), amount: tx.price });
      if (config.mode === "production") {
        const result = await WebBrowser.openAuthSessionAsync(paymentPageUrl(payment, method), RETURN_URL);
        // Android는 앱 링크로 돌아오면서 라우터가 직접 /payments/return을 연다. iOS만 여기서 이동한다.
        if (result.type === "success" && Platform.OS !== "android") {
          const params = Linking.parse(result.url).queryParams ?? {};
          router.replace({ pathname: "/payments/return", params: params as Record<string, string> });
        }
      } else {
        const paid = await confirm.mutateAsync({
          orderId: payment.orderId, paymentKey: sandboxPaymentKey(method), amount: payment.amount,
        });
        router.replace(`/payments/${paid.id}`);
      }
    } catch (error) {
      Alert.alert("결제 실패", apiErrorDetail(error) ?? "결제를 시작하지 못했습니다. 잠시 후 다시 시도해 주세요.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <Card>
        <CardTitle>{tx.materialTitle || `자재 #${tx.materialId}`}</CardTitle>
        <Row label="판매자" value={tx.sellerName || "알 수 없음"} />
        {tx.quantity !== undefined ? <Row label="수량" value={String(tx.quantity)} /> : null}
        <Row label="결제 금액" value={formatWon(tx.price)} strong />
      </Card>

      <Card>
        <CardTitle>판매자 정보</CardTitle>
        {sellerInfoRows(seller).map(({ label, value }) => (
          <Row key={label} label={label} value={value} />
        ))}
        {seller.businessType === "INDIVIDUAL" ? (
          <Text className="mt-3 text-xs leading-[18px] text-ink-2">
            사업자가 아닌 개인 판매자와의 거래에는 전자상거래법의 청약철회 규정이 적용되지 않을 수 있습니다.
          </Text>
        ) : null}
      </Card>

      <Card>
        <CardTitle>결제수단</CardTitle>
        <View accessibilityRole="radiogroup" className="mt-3 gap-2">
          {config.methods.map((value) => {
            const selected = method === value;
            return (
              <TouchableOpacity
                key={value}
                accessibilityRole="radio"
                accessibilityState={{ checked: selected }}
                onPress={() => setMethod(value)}
                className={`min-h-[60px] justify-center rounded-field border-[1.5px] px-4 py-3 ${
                  selected ? "border-primary bg-accent" : "border-line bg-surface"
                }`}
              >
                <Text className="text-[15px] font-semibold text-ink">{PAYMENT_METHOD_LABELS[value]}</Text>
                <Text className="mt-0.5 text-xs text-ink-2">{PAYMENT_METHOD_HINTS[value]}</Text>
              </TouchableOpacity>
            );
          })}
        </View>
      </Card>

      <Card>
        <Text className="text-sm leading-[21px] text-ink-2">구매확정 전까지 판매자에게 대금을 지급하지 않습니다.</Text>
        <Text className="mt-2 text-sm leading-[21px] text-ink-2">
          판매자가 전달을 완료하면 직거래는 {config.directAutoConfirmDays}일, 택배·화물은 {config.deliveryAutoConfirmDays}일
          뒤 자동으로 구매확정됩니다. 문제가 있으면 그 전에 신고해 주세요.
        </Text>
        <Text className="mt-2 text-sm leading-[21px] text-ink-2">{BROKER_NOTICE}</Text>
        <TouchableOpacity accessibilityRole="link" onPress={() => router.push("/(legal)/refund")} className="min-h-[44px] justify-center">
          <Text className="text-sm font-semibold text-ink underline">취소·환불 정책</Text>
        </TouchableOpacity>
      </Card>

      {config.mode === "sandbox" ? <SandboxBadge /> : null}
      <Button
        variant="primary"
        disabled={busy || !method}
        label={busy ? "처리 중..." : `${formatWon(tx.price)} 결제하기`}
        onPress={() => void pay()}
      />
    </>
  );
}

function CheckoutContent({ transactionId }: { transactionId: number }) {
  const router = useRouter();
  const tx = useTransactionDetail(transactionId);
  const config = usePaymentConfig();
  const { data: me } = useCurrentUser();
  const isBuyer = !!me && me.id === tx.data?.buyerId;
  const seller = useSellerInfo(isBuyer ? transactionId : 0);

  if (tx.isLoading || config.isLoading || seller.isLoading) return <Loading />;
  if (!tx.data || !config.data || seller.isError) {
    return (
      <Notice title="결제 정보를 불러오지 못했습니다.">
        <Button
          label="다시 시도"
          onPress={() => {
            void tx.refetch();
            void config.refetch();
            void seller.refetch();
          }}
        />
      </Notice>
    );
  }
  const { payment, paymentAvailable, status, price } = tx.data;
  if (me && !isBuyer) return <Notice title="구매자만 결제할 수 있습니다." />;
  if (payment && (isPaymentInProgress(payment.status) || ["CONFIRMED", "SETTLED"].includes(payment.status))) {
    return (
      <Notice title="이미 결제한 거래입니다.">
        <Button variant="primary" label="결제 상세 보기" onPress={() => router.replace(`/payments/${payment.id}`)} />
      </Notice>
    );
  }
  if (!config.data.enabled || paymentAvailable === false) return <Notice title="안전결제를 준비하고 있습니다." />;
  if (status === "PENDING") {
    return <Notice title="판매자의 확인을 기다리고 있습니다." body="판매자가 거래를 확인하면 결제할 수 있습니다." />;
  }
  if (status !== "CONFIRMED" || price <= 0) return <Notice title="결제할 수 없는 거래입니다." />;
  if (!seller.data) return <Loading />;
  if (!seller.data.registered) {
    return (
      <Notice
        title="판매자의 정산 정보 등록을 기다리고 있습니다."
        body="판매자가 등록을 마치면 결제할 수 있습니다. 채팅으로 등록을 요청해 주세요."
      />
    );
  }
  return <CheckoutForm tx={tx.data} config={config.data} seller={seller.data} />;
}

export default function CheckoutScreen() {
  const { transactionId } = useLocalSearchParams<{ transactionId: string }>();
  return (
    <ScrollView className="flex-1 bg-canvas" contentContainerStyle={{ padding: 16, gap: 12, paddingBottom: 40 }}>
      <CheckoutContent transactionId={Number(transactionId) || 0} />
    </ScrollView>
  );
}
