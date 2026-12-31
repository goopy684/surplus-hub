"use client";

import { useState, type FormEvent } from "react";
import {
  BUSINESS_TYPE_LABELS,
  formatBusinessNumber,
  isValidPhone,
  payoutAccountState,
  usePayoutAccount,
  useSavePayoutAccount,
  type PayoutAccount,
  type PayoutAccountInput,
  type SellerBusinessType,
} from "@repo/core";
import { AuthGate } from "../../../components/AuthGate";
import {
  BankAccountFields, CARD, EMPTY_ACCOUNT, ErrorText, FIELD, LABEL, Loading, Notice, PRIMARY_BUTTON, PaymentPage, Row,
  SECONDARY_BUTTON, isAccountComplete,
} from "../../../components/payments/ui";
import { apiErrorDetail } from "../../../utils/apiError";

const BUSINESS_FIELDS = [
  { key: "businessNumber", label: "사업자등록번호", max: 20, inputMode: "numeric" },
  { key: "companyName", label: "상호", max: 100, inputMode: "text" },
  { key: "representativeName", label: "대표자명", max: 100, inputMode: "text" },
  { key: "businessAddress", label: "사업장 주소", max: 200, inputMode: "text" },
] as const;

function CurrentAccount({ account }: { account: PayoutAccount }) {
  const state = payoutAccountState(account);
  return (
    <section className={CARD}>
      <h2 className="text-base font-bold text-foreground">등록한 계좌</h2>
      <dl className="mt-2">
        <Row label={account.bankName}><span className="tabular">****{account.accountLast4}</span></Row>
        <Row label="예금주">{account.holderName}</Row>
        <Row label="판매자 유형">{BUSINESS_TYPE_LABELS[account.businessType]}</Row>
        {account.businessNumber && <Row label="사업자등록번호"><span className="tabular">{formatBusinessNumber(account.businessNumber)}</span></Row>}
        {state && <Row label="정산 상태">{state.label}</Row>}
      </dl>
      {state?.guide && (
        <p className="mt-3 rounded-field bg-field px-3 py-2.5 text-sm leading-relaxed text-foreground">
          {state.guide}
        </p>
      )}
    </section>
  );
}

function PayoutForm({ account }: { account: PayoutAccount | null }) {
  const save = useSavePayoutAccount();
  // 계좌번호는 서버가 돌려주지 않으므로 바꿀 때마다 다시 입력한다
  const [form, setForm] = useState<PayoutAccountInput>({
    ...EMPTY_ACCOUNT,
    businessType: account?.businessType ?? "INDIVIDUAL",
    businessNumber: account?.businessNumber ?? "",
    companyName: account?.companyName ?? "",
    representativeName: account?.representativeName ?? "",
    businessAddress: account?.businessAddress ?? "",
    phone: account?.phone ?? "",
  });
  const isBusiness = form.businessType !== "INDIVIDUAL";
  const ready =
    isAccountComplete(form) &&
    isValidPhone(form.phone) &&
    (!isBusiness || BUSINESS_FIELDS.every(({ key }) => !!form[key]?.trim()));

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    const { bankCode, accountNumber, holderName, businessType, phone } = form;
    save.mutate(isBusiness ? form : { bankCode, accountNumber, holderName, businessType, phone }, {
      onSuccess: () => setForm((prev) => ({ ...prev, ...EMPTY_ACCOUNT })),
    });
  };

  return (
    <form onSubmit={handleSubmit} className={`${CARD} space-y-4`}>
      <h2 className="text-base font-bold text-foreground">{account ? "계좌 바꾸기" : "정산 계좌 등록"}</h2>
      <label className={LABEL}>
        판매자 유형
        <select
          value={form.businessType}
          onChange={(e) => setForm({ ...form, businessType: e.target.value as SellerBusinessType })}
          className={FIELD}
        >
          {Object.entries(BUSINESS_TYPE_LABELS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </label>
      {isBusiness &&
        BUSINESS_FIELDS.map(({ key, label, max, inputMode }) => (
          <label key={key} className={LABEL}>
            {label}
            <input
              required
              maxLength={max}
              inputMode={inputMode}
              value={form[key] ?? ""}
              onChange={(e) => setForm({ ...form, [key]: e.target.value })}
              className={FIELD}
            />
          </label>
        ))}
      <label className={LABEL}>
        휴대전화 번호
        <input
          required
          type="tel"
          autoComplete="tel"
          value={form.phone}
          onChange={(e) => setForm({ ...form, phone: e.target.value })}
          className={`${FIELD} tabular`}
        />
      </label>
      <BankAccountFields value={form} onChange={(bank) => setForm({ ...form, ...bank })} />
      <p className="text-xs leading-relaxed text-muted-foreground">
        계좌는 판매 대금을 보내는 데만 쓰며, 번호를 암호화해 저장하고 끝 4자리만 보여드립니다.
        {isBusiness && " 상호·대표자명·사업자등록번호·주소·전화번호는 법에 따라 결제 전 구매자에게 보입니다."}
      </p>
      <ErrorText>
        {save.isError && (apiErrorDetail(save.error) ?? "저장하지 못했습니다. 입력한 내용을 확인해 주세요.")}
      </ErrorText>
      {save.isSuccess && (
        <p role="status" className="rounded-field border border-olive-bd bg-olive-bg px-3 py-2.5 text-sm text-olive-tx">
          정산 계좌를 저장했습니다.
        </p>
      )}
      <button type="submit" disabled={!ready || save.isPending} className={PRIMARY_BUTTON}>
        {save.isPending ? "저장 중..." : "저장"}
      </button>
    </form>
  );
}

function PayoutContent() {
  const { data, isLoading, isError, refetch } = usePayoutAccount();
  if (isLoading) return <Loading />;
  if (isError || data === undefined) {
    return (
      <Notice
        title="정산 계좌를 불러오지 못했습니다."
        action={
          <button type="button" onClick={() => void refetch()} className={SECONDARY_BUTTON}>
            다시 시도
          </button>
        }
      />
    );
  }
  return (
    <>
      {data && <CurrentAccount account={data} />}
      <PayoutForm account={data} />
    </>
  );
}

export default function PayoutAccountPage() {
  return (
    <AuthGate title="정산 계좌는 로그인 후 이용 가능합니다">
      <PaymentPage title="정산 계좌">
        <PayoutContent />
      </PaymentPage>
    </AuthGate>
  );
}
