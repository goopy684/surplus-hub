import { useState } from "react";
import { ActivityIndicator, Alert, FlatList, Text, View } from "react-native";
import { useRouter } from "expo-router";
import {
  canCheckout,
  formatWon,
  isPaymentInProgress,
  paymentStatusLabel,
  useCompleteTransaction,
  useConfirmTransaction,
  useMyTransactions,
  needsPayoutAccount,
  usePaymentConfig,
  usePayoutAccount,
  type PaymentRole,
  type Transaction,
} from "@repo/core";
import { Chip } from "../../components/Chip";
import { Button, Notice, apiErrorDetail } from "../../components/payments/ui";

const TRANSACTION_LABELS: Record<string, string> = {
  PENDING: "대기중",
  CONFIRMED: "확인됨",
  COMPLETED: "완료",
  CANCELLED: "취소됨",
};

/** 정산 정보가 없으면 구매자가 결제할 수 없다. */
function PayoutAccountBanner() {
  const router = useRouter();
  const { data, isSuccess } = usePayoutAccount();
  if (!isSuccess || data) return null;
  return (
    <Notice title="정산 계좌를 등록해 주세요" body="등록해야 구매자가 안전결제로 결제하고, 판매 대금을 받을 수 있습니다.">
      <Button label="정산 계좌 등록" onPress={() => router.push("/payments/payout")} />
    </Notice>
  );
}

function TransactionCard({ tx, role, enabled }: { tx: Transaction; role: PaymentRole; enabled: boolean }) {
  const router = useRouter();
  const { data: config } = usePaymentConfig();
  const confirm = useConfirmTransaction();
  const complete = useCompleteTransaction();
  const busy = confirm.isPending || complete.isPending;
  const payable = role === "buyer" && enabled && canCheckout(tx, config);
  const canComplete = role === "buyer" && tx.status === "CONFIRMED" && !isPaymentInProgress(tx.payment?.status);
  const paymentRef = tx.payment && tx.payment.status !== "PENDING" ? tx.payment : undefined;
  const onError = (error: Error) => Alert.alert("처리 실패", apiErrorDetail(error) ?? "잠시 후 다시 시도해 주세요.");

  return (
    <View className="rounded-card border border-line-2 bg-surface p-4">
      <View className="flex-row items-start justify-between gap-3">
        <View className="flex-1">
          <Text numberOfLines={2} className="text-[15px] font-semibold leading-[21px] text-ink">
            {tx.materialTitle || `자재 #${tx.materialId}`}
          </Text>
          <Text className="mt-1 text-xs text-ink-2">
            {role === "buyer" ? `판매자: ${tx.sellerName || "알 수 없음"}` : `구매자: ${tx.buyerName || "알 수 없음"}`}
            {tx.quantity !== undefined ? ` · 수량 ${tx.quantity}` : ""}
          </Text>
          <Text className="mt-0.5 text-xs text-ink-2">{new Date(tx.createdAt).toLocaleDateString("ko-KR")}</Text>
        </View>
        <View className="items-end gap-1.5">
          <Text className="text-base font-bold text-ink">{formatWon(tx.price)}</Text>
          <Text className="rounded-chip border border-line px-2 py-0.5 text-xs font-semibold text-ink-2">
            {TRANSACTION_LABELS[tx.status] ?? tx.status}
          </Text>
        </View>
      </View>
      {paymentRef || payable || canComplete || (role === "seller" && tx.status === "PENDING") ? (
        <View className="mt-3 gap-2">
          {paymentRef ? (
            <Button
              label={`${paymentStatusLabel(paymentRef.status, role)} · 상세`}
              onPress={() => router.push(`/payments/${paymentRef.id}`)}
            />
          ) : null}
          {payable ? (
            <Button variant="primary" label="결제하기" onPress={() => router.push(`/payments/checkout/${tx.id}`)} />
          ) : null}
          {role === "seller" && tx.status === "PENDING" ? (
            <Button disabled={busy} label="거래 확인" onPress={() => confirm.mutate(tx.id, { onError })} />
          ) : null}
          {canComplete ? (
            <Button
              disabled={busy}
              label={payable ? "직접 거래 완료" : "완료"}
              onPress={() =>
                Alert.alert("거래를 완료할까요?", "자재를 받은 뒤에 완료해 주세요. 되돌릴 수 없습니다.", [
                  { text: "취소", style: "cancel" },
                  { text: "완료", onPress: () => complete.mutate(tx.id, { onError }) },
                ])
              }
            />
          ) : null}
        </View>
      ) : null}
    </View>
  );
}

export default function TransactionsScreen() {
  const router = useRouter();
  const [role, setRole] = useState<PaymentRole>("buyer");
  const { data, isLoading, error, refetch, isRefetching } = useMyTransactions({ limit: 50, role });
  const { data: config } = usePaymentConfig();
  const enabled = !!config?.enabled;

  return (
    <FlatList
      className="flex-1 bg-canvas"
      data={data?.data ?? []}
      keyExtractor={(item) => item.id}
      contentContainerStyle={{ padding: 16, gap: 12, flexGrow: 1 }}
      refreshing={isRefetching}
      onRefresh={() => void refetch()}
      ListHeaderComponent={
        <View className="gap-3">
          <View className="flex-row gap-2">
            <Chip label="구매" selected={role === "buyer"} onPress={() => setRole("buyer")} />
            <Chip label="판매" selected={role === "seller"} onPress={() => setRole("seller")} />
          </View>
          {enabled && role === "seller" ? (
            <>
              {needsPayoutAccount(config, data?.data ?? []) ? <PayoutAccountBanner /> : null}
              <Button label="정산 계좌 관리" onPress={() => router.push("/payments/payout")} />
            </>
          ) : null}
          {error ? <Text className="text-base text-ink-2">거래 내역을 불러오지 못했습니다.</Text> : null}
        </View>
      }
      ListEmptyComponent={
        isLoading ? (
          <ActivityIndicator size="large" color="#1E3FCC" className="mt-10" />
        ) : error ? null : (
          <Notice title={role === "buyer" ? "구매 내역이 없습니다" : "판매 내역이 없습니다"} />
        )
      }
      renderItem={({ item }) => <TransactionCard tx={item} role={role} enabled={enabled} />}
    />
  );
}
