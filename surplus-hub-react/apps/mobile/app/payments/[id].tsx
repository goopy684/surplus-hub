import { useState } from "react";
import { Alert, KeyboardAvoidingView, Platform, ScrollView, Text, TouchableOpacity, View } from "react-native";
import { useLocalSearchParams, useRouter } from "expo-router";
import {
  PAYMENT_METHOD_LABELS,
  formatPaymentTime,
  formatWon,
  isValidAccountNumber,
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
  type BankAccountInput,
  type DeliveryType,
  type Payment,
} from "@repo/core";
import {
  BankAccountFields, Button, Card, CardTitle, Field, Loading, Notice, Row, SandboxBadge, apiErrorDetail,
} from "../../components/payments/ui";

type Panel = "deliver" | "dispute" | "refundAccount";
const EMPTY_ACCOUNT: BankAccountInput = { bankCode: "", accountNumber: "", holderName: "" };

/** 계좌가 없으면 정산이 멈추므로 판매자에게 등록을 안내한다. */
function PayoutAccountNotice() {
  const router = useRouter();
  const { data, isSuccess } = usePayoutAccount();
  if (!isSuccess || data) return null;
  return (
    <Notice title="정산 계좌를 등록해 주세요" body="등록해야 구매확정 뒤 대금을 받을 수 있습니다.">
      <Button label="정산 계좌 등록" onPress={() => router.push("/payments/payout")} />
    </Notice>
  );
}

function PaymentView({ payment, viewerId }: { payment: Payment; viewerId?: string }) {
  const router = useRouter();
  const role = paymentRole(payment, viewerId);
  const actions = paymentActions(payment, role);
  const { data: config } = usePaymentConfig();
  const sandbox = !!config?.enabled && config.mode === "sandbox";
  const cancel = useCancelPayment();
  const deliver = useDeliverPayment();
  const purchase = useConfirmPurchase();
  const dispute = useOpenPaymentDispute();
  const refund = useSetRefundAccount();
  const deposit = useSimulateSandboxDeposit();

  const [panel, setPanel] = useState<Panel | null>(null);
  const [reason, setReason] = useState("");
  const [account, setAccount] = useState(EMPTY_ACCOUNT);
  const busy = [cancel, deliver, purchase, dispute, refund, deposit].some((m) => m.isPending);
  const toggle = (next: Panel) => setPanel(panel === next ? null : next);

  const run = async (action: () => Promise<unknown>, next: Panel | null = null): Promise<boolean> => {
    try {
      await action();
      setPanel(next);
      setReason("");
      setAccount(EMPTY_ACCOUNT);
      return true;
    } catch (error) {
      Alert.alert("처리 실패", apiErrorDetail(error) ?? "처리하지 못했습니다. 잠시 후 다시 시도해 주세요.");
      return false;
    }
  };
  const ask = (title: string, body: string, confirmLabel: string, action: () => Promise<unknown>) =>
    Alert.alert(title, body, [
      { text: "닫기", style: "cancel" },
      { text: confirmLabel, onPress: () => void run(action) },
    ]);
  const askCancel = () =>
    ask(
      actions.cancelRefunds ? "결제를 취소하고 환불받을까요?" : "결제를 취소할까요?",
      actions.cancelRefunds
        ? `${formatWon(payment.amount)}을 환불하고 거래를 취소합니다. 되돌릴 수 없습니다.`
        : "입금 전이라 환불할 금액은 없습니다. 취소한 뒤 다시 결제할 수 있습니다.",
      actions.cancelRefunds ? "취소하고 환불받기" : "결제 취소",
      () => cancel.mutateAsync({ orderId: payment.orderId, reason: "구매자 취소" })
    );

  // 입금된 가상계좌를 환불하려면 돌려받을 계좌가 먼저 있어야 한다
  const needsRefundAccount = actions.refundAccount && !payment.refundAccountRegistered;
  const waiting = payment.status === "WAITING_DEPOSIT" ? payment.virtualAccount : null;
  const accountReady = !!account.bankCode && isValidAccountNumber(account.accountNumber) && !!account.holderName.trim();
  const sendDelivery = (deliveryType: DeliveryType) =>
    void run(() => deliver.mutateAsync({ id: payment.id, deliveryType }));

  return (
    <>
      <Card>
        <Text className="text-xs font-semibold text-ink-2">{payment.materialTitle}</Text>
        <Text className="mt-1 text-[22px] font-extrabold tracking-[-0.6px] text-ink">
          {paymentStatusLabel(payment.status, role)}
        </Text>
        <Text className="mt-2 text-sm leading-[21px] text-ink-2">{paymentGuide(payment.status, role)}</Text>
        {payment.status === "DELIVERED" && payment.autoConfirmDueAt ? (
          <Text className="mt-2 text-sm leading-[21px] text-ink">
            <Text className="font-bold">{formatPaymentTime(payment.autoConfirmDueAt)}</Text>에 자동으로 구매확정됩니다.
          </Text>
        ) : null}
        {payment.status === "DISPUTED" && payment.disputeReason ? (
          <View className="mt-3 rounded-field bg-field px-3 py-2.5">
            <Text className="text-sm leading-[21px] text-ink">신고 내용: {payment.disputeReason}</Text>
          </View>
        ) : null}
        <View className="mt-4 gap-3">
          {paymentTimeline(payment, role).map((step) => (
            <View
              key={step.label}
              accessible
              accessibilityLabel={`${step.label}${step.done ? ` ${formatPaymentTime(step.at)}` : ", 아직"}`}
              className="flex-row items-center gap-3"
            >
              <View className={`h-2.5 w-2.5 rounded-full ${step.done ? "bg-primary" : "border-[1.5px] border-line bg-surface"}`} />
              <Text className={`flex-1 text-sm ${step.done ? "font-semibold text-ink" : "text-ink-2"}`}>{step.label}</Text>
              {step.at ? <Text className="text-xs text-ink-2">{formatPaymentTime(step.at)}</Text> : null}
            </View>
          ))}
        </View>
      </Card>

      {waiting ? (
        <Card>
          <CardTitle>입금할 계좌</CardTitle>
          <Row label={waiting.bankName} value={waiting.accountNumber} strong />
          <Row label="입금 금액" value={formatWon(payment.amount)} />
          {waiting.dueAt ? <Row label="입금 기한" value={`${formatPaymentTime(waiting.dueAt)}까지`} /> : null}
          <Text className="mt-3 text-xs text-ink-2">계좌번호를 길게 누르면 복사할 수 있습니다.</Text>
        </Card>
      ) : null}

      {role === "seller" ? <PayoutAccountNotice /> : null}

      <Card>
        <CardTitle>결제 정보</CardTitle>
        {role !== "seller" ? <Row label="판매자" value={payment.sellerName || "알 수 없음"} /> : null}
        {role !== "buyer" ? <Row label="구매자" value={payment.buyerName || "알 수 없음"} /> : null}
        {payment.method ? <Row label="결제수단" value={PAYMENT_METHOD_LABELS[payment.method]} /> : null}
        <Row label="결제 금액" value={formatWon(payment.amount)} strong />
        {role === "seller" ? (
          <>
            <Row label={`중개 수수료 (${payment.commissionRate}%)`} value={formatWon(payment.commissionAmount)} />
            <Row label="정산 금액" value={formatWon(payment.amount - payment.commissionAmount)} strong />
          </>
        ) : null}
        {role === "buyer" && payment.refundAccountRegistered ? <Row label="환불 계좌" value="등록함" /> : null}
      </Card>

      {sandbox ? <SandboxBadge /> : null}

      {panel === "deliver" ? (
        <Card>
          <CardTitle>어떻게 전달했나요?</CardTitle>
          <View className="mt-3 gap-2">
            <Button disabled={busy} label="직거래로 전달" onPress={() => sendDelivery("DIRECT")} />
            <Button disabled={busy} label="택배·화물로 발송" onPress={() => sendDelivery("DELIVERY")} />
          </View>
        </Card>
      ) : null}

      {panel === "refundAccount" ? (
        <Card>
          <CardTitle>환불받을 계좌</CardTitle>
          <Text className="mb-4 mt-2 text-sm leading-[21px] text-ink-2">가상계좌로 결제한 금액은 이 계좌로 돌려드립니다.</Text>
          <BankAccountFields value={account} onChange={(next) => setAccount((prev) => ({ ...prev, ...next }))} />
          <View className="mt-4">
            <Button
              disabled={busy || !accountReady}
              label="환불 계좌 저장"
              onPress={() => void run(() => refund.mutateAsync({ id: payment.id, ...account }))}
            />
          </View>
        </Card>
      ) : null}

      {panel === "dispute" ? (
        <Card>
          <CardTitle>어떤 문제가 있나요?</CardTitle>
          <View className="mt-3 gap-3">
            <Field
              label="문제 내용"
              value={reason}
              onChangeText={setReason}
              multiline
              textAlignVertical="top"
              maxLength={1000}
              placeholder="예: 받은 수량이 다르거나 파손된 자재가 있습니다."
            />
            <Text className="text-sm leading-[21px] text-ink-2">
              신고하면 운영팀이 확인할 때까지 대금 지급과 자동 구매확정을 멈춥니다. 상대방에게도 알려드립니다.
            </Text>
            <Button
              disabled={busy || !reason.trim()}
              label="문제 신고하기"
              onPress={() =>
                void run(
                  () => dispute.mutateAsync({ id: payment.id, reason: reason.trim() }),
                  needsRefundAccount ? "refundAccount" : null
                )
              }
            />
          </View>
        </Card>
      ) : null}

      <View className="gap-2">
        {actions.pay ? (
          <Button variant="primary" label="결제하기" onPress={() => router.push(`/payments/checkout/${payment.transactionId}`)} />
        ) : null}
        {actions.confirmPurchase ? (
          <Button
            variant="primary"
            disabled={busy}
            label="구매확정"
            onPress={() =>
              ask("구매를 확정할까요?", "판매자에게 대금을 지급하며 되돌릴 수 없습니다.", "구매확정", () =>
                purchase.mutateAsync(payment.id)
              )
            }
          />
        ) : null}
        {actions.deliver ? (
          <Button variant="primary" disabled={busy} label="전달 완료" onPress={() => toggle("deliver")} />
        ) : null}
        {sandbox && role === "buyer" && payment.status === "WAITING_DEPOSIT" ? (
          <Button disabled={busy} label="입금된 것으로 처리 (테스트)" onPress={() => void run(() => deposit.mutateAsync(payment.id))} />
        ) : null}
        {actions.dispute ? <Button disabled={busy} label="문제 신고" onPress={() => toggle("dispute")} /> : null}
        {actions.refundAccount ? (
          <Button
            disabled={busy}
            label={payment.refundAccountRegistered ? "환불 계좌 변경" : "환불 계좌 등록"}
            onPress={() => toggle("refundAccount")}
          />
        ) : null}
        {actions.cancel ? (
          <Button
            variant="destructive"
            disabled={busy}
            label={actions.cancelRefunds ? "취소·환불" : "결제 취소"}
            onPress={() => {
              if (actions.cancelRefunds && needsRefundAccount) {
                setPanel("refundAccount");
                Alert.alert("환불 계좌가 필요합니다", "가상계좌로 결제한 금액을 돌려받을 계좌를 먼저 등록해 주세요.");
              } else {
                askCancel();
              }
            }}
          />
        ) : null}
        <TouchableOpacity
          accessibilityRole="link"
          onPress={() => router.push("/(legal)/refund")}
          className="min-h-[44px] items-center justify-center"
        >
          <Text className="text-xs text-ink-2 underline">취소·환불 정책</Text>
        </TouchableOpacity>
      </View>
    </>
  );
}

export default function PaymentDetailScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const { data: payment, isLoading, refetch } = usePayment(Number(id) || 0);
  const { data: me } = useCurrentUser();
  return (
    <KeyboardAvoidingView className="flex-1" behavior={Platform.OS === "ios" ? "padding" : undefined}>
      <ScrollView
        className="flex-1 bg-canvas"
        contentContainerStyle={{ padding: 16, gap: 12, paddingBottom: 40 }}
        keyboardShouldPersistTaps="handled"
      >
        {isLoading ? (
          <Loading />
        ) : payment ? (
          <PaymentView payment={payment} viewerId={me?.id} />
        ) : (
          <Notice title="결제를 불러오지 못했습니다.">
            <Button label="다시 시도" onPress={() => void refetch()} />
          </Notice>
        )}
      </ScrollView>
    </KeyboardAvoidingView>
  );
}
