"use client";

import type { ReactNode } from "react";
import { useRouter } from "next/navigation";
import { BANKS, isValidAccountNumber, type BankAccountInput } from "@repo/core";

export const PRIMARY_BUTTON =
  "flex min-h-[56px] w-full items-center justify-center rounded-btn bg-primary px-4 text-base font-bold text-primary-foreground transition-colors hover:bg-primary-dark active:bg-primary-dark disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2";
export const SECONDARY_BUTTON =
  "flex min-h-[48px] w-full items-center justify-center rounded-btn border border-line bg-surface px-4 text-sm font-semibold text-foreground transition-colors hover:bg-field active:bg-field disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";
export const FIELD =
  "mt-1.5 w-full min-h-[52px] rounded-field border-[1.5px] border-line bg-surface px-3.5 py-3 text-[15.5px] text-foreground outline-none focus:border-primary focus:ring-2 focus:ring-primary/20 disabled:opacity-60";
export const LABEL = "block text-sm font-semibold text-foreground";
export const CARD = "rounded-card border border-line-2 bg-surface p-5";

export function PaymentPage({ title, children }: { title: string; children: ReactNode }) {
  const router = useRouter();
  return (
    <div className="min-h-screen bg-canvas pb-28">
      <div className="sticky top-0 z-10 flex h-14 items-center gap-1 border-b border-line-2 bg-surface px-2">
        <button
          type="button"
          aria-label="뒤로가기"
          onClick={() => router.back()}
          className="flex h-11 w-11 items-center justify-center rounded-full text-foreground transition-colors hover:bg-field focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" strokeWidth={1.8} stroke="currentColor" aria-hidden="true" className="h-5 w-5">
            <path strokeLinecap="round" strokeLinejoin="round" d="M15.75 19.5 8.25 12l7.5-7.5" />
          </svg>
        </button>
        <h1 className="text-[17px] font-extrabold tracking-[-0.4px] text-foreground">{title}</h1>
      </div>
      <div className="mx-auto max-w-lg space-y-3 px-4 py-4">{children}</div>
    </div>
  );
}

export function Loading() {
  return (
    <div role="status" aria-label="불러오는 중" className="flex items-center justify-center py-20">
      <div className="h-8 w-8 animate-spin rounded-full border-b-2 border-primary" />
    </div>
  );
}

export function Notice({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className={`${CARD} text-center`}>
      <p className="text-base font-bold text-foreground">{title}</p>
      {children && <div className="mt-2 text-sm leading-relaxed text-muted-foreground">{children}</div>}
      {action && <div className="mt-5">{action}</div>}
    </div>
  );
}

export function ErrorText({ children }: { children?: ReactNode }) {
  return children ? (
    <p role="alert" className="rounded-field border border-destructive/30 bg-destructive/5 px-3 py-2.5 text-sm text-destructive">
      {children}
    </p>
  ) : null;
}

export function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 py-1.5 text-sm">
      <dt className="shrink-0 text-muted-foreground">{label}</dt>
      <dd className="text-right font-medium text-foreground">{children}</dd>
    </div>
  );
}

export function SandboxBadge() {
  return (
    <p className="rounded-field bg-field px-3 py-2.5 text-xs leading-relaxed text-muted-foreground">
      <strong className="font-bold text-foreground">테스트 결제</strong> · 실제로 돈이 빠져나가지 않습니다.
    </p>
  );
}

export const EMPTY_ACCOUNT: BankAccountInput = { bankCode: "", accountNumber: "", holderName: "" };

export const isAccountComplete = (value: BankAccountInput): boolean =>
  !!value.bankCode && isValidAccountNumber(value.accountNumber) && !!value.holderName.trim();

/** 환불 계좌와 정산 계좌가 함께 쓰는 입력칸 */
export function BankAccountFields({
  value,
  onChange,
}: {
  value: BankAccountInput;
  onChange: (next: BankAccountInput) => void;
}) {
  return (
    <div className="space-y-4">
      <label className={LABEL}>
        은행
        <select
          required
          value={value.bankCode}
          onChange={(e) => onChange({ ...value, bankCode: e.target.value })}
          className={FIELD}
        >
          <option value="">은행을 선택해 주세요</option>
          {BANKS.map((bank) => (
            <option key={bank.code} value={bank.code}>
              {bank.name}
            </option>
          ))}
        </select>
      </label>
      <label className={LABEL}>
        계좌번호
        <input
          required
          inputMode="numeric"
          autoComplete="off"
          value={value.accountNumber}
          onChange={(e) => onChange({ ...value, accountNumber: e.target.value })}
          className={`${FIELD} tabular`}
        />
      </label>
      <label className={LABEL}>
        예금주
        <input
          required
          maxLength={50}
          autoComplete="off"
          value={value.holderName}
          onChange={(e) => onChange({ ...value, holderName: e.target.value })}
          className={FIELD}
        />
      </label>
    </div>
  );
}
