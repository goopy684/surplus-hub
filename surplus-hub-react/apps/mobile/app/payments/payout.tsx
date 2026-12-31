import { useState } from "react";
import { Alert, KeyboardAvoidingView, Platform, ScrollView, Text, View } from "react-native";
import {
  BUSINESS_TYPE_LABELS,
  formatBusinessNumber,
  isValidAccountNumber,
  isValidPhone,
  payoutAccountState,
  usePayoutAccount,
  useSavePayoutAccount,
  type PayoutAccount,
  type PayoutAccountInput,
  type SellerBusinessType,
} from "@repo/core";
import { Chip } from "../../components/Chip";
import { BankAccountFields, Button, Card, CardTitle, Field, Loading, Notice, Row, apiErrorDetail } from "../../components/payments/ui";

const BUSINESS_FIELDS = [
  { key: "businessNumber", label: "사업자등록번호", max: 20 },
  { key: "companyName", label: "상호", max: 100 },
  { key: "representativeName", label: "대표자명", max: 100 },
  { key: "businessAddress", label: "사업장 주소", max: 200 },
] as const;

function CurrentAccount({ account }: { account: PayoutAccount }) {
  const state = payoutAccountState(account);
  return (
    <Card>
      <CardTitle>등록한 계좌</CardTitle>
      <Row label={account.bankName} value={`****${account.accountLast4}`} />
      <Row label="예금주" value={account.holderName} />
      <Row label="판매자 유형" value={BUSINESS_TYPE_LABELS[account.businessType]} />
      {account.businessNumber ? <Row label="사업자등록번호" value={formatBusinessNumber(account.businessNumber)} /> : null}
      {state ? <Row label="정산 상태" value={state.label} /> : null}
      {state?.guide ? (
        <Text className="mt-3 rounded-field bg-field px-3 py-2.5 text-sm leading-[21px] text-ink">{state.guide}</Text>
      ) : null}
    </Card>
  );
}

function PayoutForm({ account }: { account: PayoutAccount | null }) {
  const save = useSavePayoutAccount();
  // 계좌번호는 서버가 돌려주지 않으므로 바꿀 때마다 다시 입력한다
  const [form, setForm] = useState<PayoutAccountInput>({
    bankCode: "",
    accountNumber: "",
    holderName: "",
    businessType: account?.businessType ?? "INDIVIDUAL",
    businessNumber: account?.businessNumber ?? "",
    companyName: account?.companyName ?? "",
    representativeName: account?.representativeName ?? "",
    businessAddress: account?.businessAddress ?? "",
    phone: account?.phone ?? "",
  });
  const update = (next: Partial<PayoutAccountInput>) => setForm((prev) => ({ ...prev, ...next }));
  const isBusiness = form.businessType !== "INDIVIDUAL";
  const ready =
    !!form.bankCode && isValidAccountNumber(form.accountNumber) && !!form.holderName.trim() && isValidPhone(form.phone) &&
    (!isBusiness || BUSINESS_FIELDS.every(({ key }) => !!form[key]?.trim()));

  const handleSave = () => {
    const { bankCode, accountNumber, holderName, businessType, phone } = form;
    save.mutate(isBusiness ? form : { bankCode, accountNumber, holderName, businessType, phone }, {
      onSuccess: () => {
        update({ bankCode: "", accountNumber: "", holderName: "" });
        Alert.alert("저장 완료", "정산 계좌를 저장했습니다.");
      },
      onError: (error) => Alert.alert("저장 실패", apiErrorDetail(error) ?? "입력한 내용을 확인해 주세요."),
    });
  };

  return (
    <Card>
      <CardTitle>{account ? "계좌 바꾸기" : "정산 계좌 등록"}</CardTitle>
      <View className="mt-4 gap-4">
        <View>
          <Text className="mb-2 text-sm font-semibold text-ink">판매자 유형</Text>
          <View className="flex-row flex-wrap gap-2">
            {(Object.entries(BUSINESS_TYPE_LABELS) as [SellerBusinessType, string][]).map(([value, label]) => (
              <Chip key={value} label={label} selected={form.businessType === value} onPress={() => update({ businessType: value })} />
            ))}
          </View>
        </View>
        {isBusiness
          ? BUSINESS_FIELDS.map(({ key, label, max }) => (
              <Field
                key={key}
                label={label}
                value={form[key] ?? ""}
                onChangeText={(value) => update({ [key]: value })}
                maxLength={max}
                keyboardType={key === "businessNumber" ? "numbers-and-punctuation" : "default"}
              />
            ))
          : null}
        <Field label="휴대전화 번호" value={form.phone} onChangeText={(phone) => update({ phone })} keyboardType="phone-pad" autoComplete="tel" />
        <BankAccountFields key={account?.updatedAt ?? "new"} value={form} onChange={update} />
        <Text className="text-xs leading-[18px] text-ink-2">
          계좌는 판매 대금을 보내는 데만 쓰며, 번호를 암호화해 저장하고 끝 4자리만 보여드립니다.
          {isBusiness ? " 상호·대표자명·사업자등록번호·주소·전화번호는 법에 따라 결제 전 구매자에게 보입니다." : ""}
        </Text>
        <Button variant="primary" disabled={!ready || save.isPending} label={save.isPending ? "저장 중..." : "저장"} onPress={handleSave} />
      </View>
    </Card>
  );
}

export default function PayoutAccountScreen() {
  const { data, isLoading, refetch } = usePayoutAccount();
  return (
    <KeyboardAvoidingView className="flex-1" behavior={Platform.OS === "ios" ? "padding" : undefined}>
      <ScrollView
        className="flex-1 bg-canvas"
        contentContainerStyle={{ padding: 16, gap: 12, paddingBottom: 40 }}
        keyboardShouldPersistTaps="handled"
      >
        {isLoading ? (
          <Loading />
        ) : data === undefined ? (
          <Notice title="정산 계좌를 불러오지 못했습니다.">
            <Button label="다시 시도" onPress={() => void refetch()} />
          </Notice>
        ) : (
          <>
            {data ? <CurrentAccount account={data} /> : null}
            <PayoutForm account={data} />
          </>
        )}
      </ScrollView>
    </KeyboardAvoidingView>
  );
}
