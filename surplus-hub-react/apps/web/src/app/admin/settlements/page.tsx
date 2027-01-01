"use client";

import { useState } from "react";
import type {
  CommissionSettings, CommissionSettingsUpdate, DisputeResolution, Payment, Settlement, SettlementStatus, TaxInvoice,
  TaxInvoiceMode,
} from "@repo/core";
import {
  useAggregateSettlements,
  useAutoConfirmPayments,
  useCommissionSettings,
  useIssueTaxInvoice,
  usePaymentDisputes,
  useProcessSettlement,
  useResolvePaymentDispute,
  useSettlements,
  useSettlementSummary,
  useSyncSettlement,
  useSyncTaxInvoice,
  useTaxInvoices,
  useUpdateCommissionSettings,
} from "@repo/core";
import { useAuth } from "../../../contexts/AuthContext";
import { apiErrorDetail } from "../../../utils/apiError";

const PAGE_SIZE = 20;

const STATUS_LABELS: Record<SettlementStatus, string> = {
  PENDING: "지급 대기",
  PAYING: "지급 중",
  COMPLETED: "지급 완료",
  FAILED: "지급 실패",
};
const FILTERS: { value: SettlementStatus | undefined; label: string }[] = [
  { value: undefined, label: "전체" },
  { value: "PENDING", label: STATUS_LABELS.PENDING },
  { value: "PAYING", label: STATUS_LABELS.PAYING },
  { value: "FAILED", label: STATUS_LABELS.FAILED },
  { value: "COMPLETED", label: STATUS_LABELS.COMPLETED },
];
const INVOICE_MODES: Record<TaxInvoiceMode, string> = {
  PLATFORM_COMMISSION: "플랫폼 수수료 (정산 단위)",
  SELLER_DIRECT: "판매자 직접 (결제 단위)",
};
const CYCLE_LABELS: Record<string, string> = { WEEKLY_THU: "매주 목요일" };

const won = (value: number) => `${value.toLocaleString("ko-KR")}원`;

const SMALL_BUTTON =
  "rounded-btn border border-line bg-surface px-3 py-1.5 text-xs font-bold text-foreground hover:bg-field focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary disabled:cursor-not-allowed disabled:opacity-50";
const INPUT =
  "mt-1 w-full rounded-field border-[1.5px] border-line bg-surface px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-primary/20 disabled:cursor-not-allowed disabled:opacity-60";

const NUMBER_FIELDS = [
  { key: "rate", label: "수수료율 (%)", min: 0, max: 100, step: 0.01 },
  { key: "minAmount", label: "최소 수수료 (원)", min: 0, max: 1_000_000_000, step: 1 },
  { key: "directAutoConfirmDays", label: "직거래 자동확정 (일)", min: 1, max: 90, step: 1 },
  { key: "deliveryAutoConfirmDays", label: "배송 자동확정 (일)", min: 1, max: 90, step: 1 },
] as const;

// update는 부모가 갖는다 — 저장 후 새 설정으로 폼이 다시 마운트돼도 결과 메시지가 남아야 한다
function CommissionForm({
  settings,
  canEdit,
  update,
}: {
  settings: CommissionSettings;
  canEdit: boolean;
  update: ReturnType<typeof useUpdateCommissionSettings>;
}) {
  const [values, setValues] = useState(() => ({
    rate: String(settings.rate),
    minAmount: String(settings.minAmount),
    directAutoConfirmDays: String(settings.directAutoConfirmDays),
    deliveryAutoConfirmDays: String(settings.deliveryAutoConfirmDays),
  }));
  const [mode, setMode] = useState<TaxInvoiceMode>(settings.taxInvoiceMode);

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!canEdit) return;
    const body: CommissionSettingsUpdate = {
      rate: Number(values.rate),
      minAmount: Number(values.minAmount),
      directAutoConfirmDays: Number(values.directAutoConfirmDays),
      deliveryAutoConfirmDays: Number(values.deliveryAutoConfirmDays),
      taxInvoiceMode: mode,
    };
    if (!window.confirm(`수수료율을 ${body.rate}%, 최소 수수료를 ${won(body.minAmount ?? 0)}으로 저장합니다.\n이후 생성되는 결제부터 적용됩니다.`)) return;
    update.mutate(body);
  };

  return (
    <form onSubmit={handleSubmit}>
      <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-5">
        {NUMBER_FIELDS.map(({ key, label, ...range }) => (
          <label key={key} className="text-xs font-medium text-foreground">
            {label}
            <input
              type="number"
              required
              {...range}
              value={values[key]}
              disabled={!canEdit}
              onChange={(e) => setValues((prev) => ({ ...prev, [key]: e.target.value }))}
              className={`${INPUT} tabular`}
            />
          </label>
        ))}
        <label className="text-xs font-medium text-foreground">
          세금계산서 방식
          <select
            value={mode}
            disabled={!canEdit}
            onChange={(e) => setMode(e.target.value as TaxInvoiceMode)}
            className={INPUT}
          >
            {Object.entries(INVOICE_MODES).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <button type="submit" disabled={!canEdit || update.isPending} className={SMALL_BUTTON}>
          {update.isPending ? "저장 중..." : "수수료 저장"}
        </button>
        <p className="text-xs text-muted-foreground">
          정산 주기 {CYCLE_LABELS[settings.settlementCycle] ?? settings.settlementCycle} · 이미 생성된 결제의 수수료는 바뀌지 않습니다.
        </p>
      </div>
      {update.isError && (
        <p role="alert" className="mt-3 text-xs text-destructive">
          {apiErrorDetail(update.error) ?? "수수료 설정을 저장하지 못했습니다."}
        </p>
      )}
      {update.isSuccess && (
        <p role="status" className="mt-3 text-xs text-olive-tx">
          수수료 설정을 저장했습니다.
        </p>
      )}
    </form>
  );
}

/** 지급 요청이나 결과 확인 뒤에 보여줄 말. 결과가 정해지지 않았으면 waiting을 쓴다. */
const payoutMessage = (waiting: string) => (data: Settlement) => {
  const result =
    data.status === "COMPLETED"
      ? "지급을 완료했습니다."
      : data.status === "FAILED"
        ? `지급에 실패했습니다. ${data.payoutFailureReason ?? ""}`.trim()
        : waiting;
  return `정산 #${data.id} ${result}`;
};

const invoiceMessage = (waiting: string) => (data: TaxInvoice) =>
  data.status === "ISSUED"
    ? `세금계산서를 발행했습니다. 승인번호 ${data.ntsConfirmNum}`
    : data.status === "FAILED"
      ? `세금계산서를 발행하지 못했습니다. ${data.providerMessage ?? ""}`.trim()
      : `세금계산서 ${waiting}`;

export default function AdminSettlementsPage() {
  const { user } = useAuth();
  const canEdit = !!user?.isSuperuser || ["SUPER_ADMIN", "ADMIN"].includes(user?.adminRole ?? "");

  const [status, setStatus] = useState<SettlementStatus | undefined>(undefined);
  const [page, setPage] = useState(0);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const summary = useSettlementSummary();
  const settlements = useSettlements({ status, skip: page * PAGE_SIZE, limit: PAGE_SIZE });
  const commission = useCommissionSettings();
  const invoices = useTaxInvoices({ limit: PAGE_SIZE });
  const disputes = usePaymentDisputes({ limit: PAGE_SIZE });

  const aggregate = useAggregateSettlements();
  const autoConfirm = useAutoConfirmPayments();
  const payout = useProcessSettlement();
  const sync = useSyncSettlement();
  const issue = useIssueTaxInvoice();
  const syncInvoice = useSyncTaxInvoice();
  const resolve = useResolvePaymentDispute();
  const updateCommission = useUpdateCommissionSettings();
  const busy =
    aggregate.isPending || autoConfirm.isPending || payout.isPending || sync.isPending || issue.isPending ||
    syncInvoice.isPending || resolve.isPending;

  const notify = <T,>(success: (data: T) => string, failure: string) => ({
    onSuccess: (data: T) => setMessage({ ok: true, text: success(data) }),
    onError: (error: Error) => setMessage({ ok: false, text: apiErrorDetail(error) ?? failure }),
  });

  const handleAggregate = () => {
    if (!window.confirm("구매확정된 결제를 판매자별 정산으로 집계합니다. 계속하시겠습니까?")) return;
    aggregate.mutate(
      undefined,
      notify((data) => (data.total ? `정산 ${data.total}건을 만들었습니다.` : "집계할 결제가 없습니다."), "집계하지 못했습니다.")
    );
  };

  const handleAutoConfirm = () => {
    if (!window.confirm("기한이 지난 결제를 모두 구매확정으로 바꿉니다. 되돌릴 수 없습니다. 계속하시겠습니까?")) return;
    autoConfirm.mutate(
      undefined,
      notify(
        (data) => (data.confirmedCount ? `결제 ${data.confirmedCount}건을 구매확정했습니다.` : "기한이 지난 결제가 없습니다."),
        "자동확정하지 못했습니다."
      )
    );
  };

  const handleProcess = (item: Settlement) => {
    const seller = item.sellerName || `판매자 #${item.sellerId}`;
    const account = `${item.bankName ?? ""} ${item.accountNumber ?? ""}`.trim();
    if (!window.confirm(`${seller}의 ${account} 계좌로 ${won(item.netAmount)}을 지급합니다. 되돌릴 수 없습니다. 계속하시겠습니까?`)) return;
    payout.mutate(
      item.id,
      notify(payoutMessage("지급을 요청했습니다. 결과가 오면 상태가 바뀝니다."), "지급 처리하지 못했습니다.")
    );
  };

  const handleSync = (item: Settlement) =>
    sync.mutate(item.id, notify(payoutMessage("아직 지급 중입니다."), "지급 결과를 확인하지 못했습니다."));

  const handleResolve = (item: Payment, resolution: DisputeResolution) => {
    const action =
      resolution === "REFUNDED"
        ? `구매자에게 ${won(item.amount)}을 환불하고 거래를 취소합니다.`
        : "구매확정으로 처리해 판매자 정산에 포함합니다.";
    if (!window.confirm(`결제 #${item.id}: ${action} 되돌릴 수 없습니다. 계속하시겠습니까?`)) return;
    resolve.mutate(
      { id: item.id, resolution },
      notify(
        () => `결제 #${item.id}을 ${resolution === "REFUNDED" ? "환불" : "구매확정"} 처리했습니다.`,
        "분쟁을 처리하지 못했습니다."
      )
    );
  };

  const handleIssue = (item: Settlement) => {
    if (!window.confirm(`정산 #${item.id}의 수수료 ${won(item.commissionAmount)}에 대해 세금계산서를 발행합니다. 계속하시겠습니까?`)) return;
    issue.mutate(
      { issuerType: "PLATFORM_COMMISSION", settlementId: item.id },
      notify(invoiceMessage("발행을 요청했습니다. 승인번호가 나오면 상태가 바뀝니다."), "세금계산서를 발행하지 못했습니다.")
    );
  };

  const handleSyncInvoice = (invoice: TaxInvoice) =>
    syncInvoice.mutate(
      invoice.id,
      notify(invoiceMessage("아직 발행 중입니다."), "세금계산서 발행 결과를 확인하지 못했습니다.")
    );

  const s = summary.data;
  const cards = s && [
    { label: "정산 대상 (미집계)", value: won(s.unsettledAmount), sub: `결제 ${s.unsettledCount}건` },
    { label: "지급 대기", value: won(s.pendingNetAmount), sub: `정산 ${s.pendingCount}건` },
    { label: "지급 완료", value: won(s.completedNetAmount), sub: `정산 ${s.completedCount}건 · 수수료 ${won(s.completedCommissionAmount)}` },
    { label: "분쟁 중", value: `${s.disputedCount}건`, sub: "자동확정·집계에서 제외" },
  ];
  const items = settlements.data?.items ?? [];
  const total = settlements.data?.total ?? 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-[22px] font-extrabold tracking-[-0.6px] text-foreground">정산 관리</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            에스크로 결제의 정산·수수료·세금계산서를 관리합니다.
            {!canEdit && " 현재 권한으로는 조회만 할 수 있습니다."}
          </p>
        </div>
        <div className="flex gap-2">
          <button type="button" onClick={handleAutoConfirm} disabled={!canEdit || busy} className={SMALL_BUTTON}>
            자동확정
          </button>
          <button type="button" onClick={handleAggregate} disabled={!canEdit || busy} className={SMALL_BUTTON}>
            집계
          </button>
        </div>
      </div>

      {message && (
        <p
          role={message.ok ? "status" : "alert"}
          className={`rounded-field border px-3 py-2 text-xs ${
            message.ok ? "border-olive-bd bg-olive-bg text-olive-tx" : "border-destructive/30 bg-destructive/5 text-destructive"
          }`}
        >
          {message.text}
        </p>
      )}

      {/* 요약 */}
      {summary.isError ? (
        <p role="alert" className="rounded-thumb border border-destructive/30 bg-destructive/5 px-4 py-3 text-sm text-destructive">
          정산 요약을 불러오는 데 실패했습니다. 잠시 후 다시 시도해주세요.
        </p>
      ) : (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {cards
            ? cards.map((card) => (
                <div key={card.label} className="rounded-card border border-line-2 bg-surface p-5">
                  <p className="text-xs font-medium text-muted-foreground">{card.label}</p>
                  <p className="mt-1 text-2xl font-bold tabular text-foreground">{card.value}</p>
                  <p className="mt-1 text-xs tabular text-muted-foreground">{card.sub}</p>
                </div>
              ))
            : Array.from({ length: 4 }).map((_, i) => <div key={i} className="h-28 animate-pulse rounded-card bg-muted" />)}
        </div>
      )}

      {/* 분쟁 */}
      {disputes.isError ? (
        <p role="alert" className="rounded-card border border-line-2 bg-surface p-5 text-xs text-destructive">
          분쟁 목록을 불러오는 데 실패했습니다.
        </p>
      ) : (
        (disputes.data?.items ?? []).length > 0 && (
          <section className="rounded-card border border-line-2 bg-surface p-5">
            <h2 className="text-sm font-semibold text-foreground">확인할 분쟁 {disputes.data?.total}건</h2>
            <ul className="mt-4 space-y-2">
              {disputes.data?.items.map((item) => (
                <li key={item.id} className="rounded-field bg-field px-3 py-3 text-xs">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      <p className="font-medium text-foreground">
                        #{item.id} {item.materialTitle} · <span className="tabular">{won(item.amount)}</span>
                      </p>
                      <p className="mt-0.5 text-muted-foreground">
                        구매자 {item.buyerName ?? `#${item.buyerId}`} · 판매자 {item.sellerName ?? `#${item.sellerId}`}
                        {item.deliveredAt ? " · 전달 후" : " · 전달 전"}
                      </p>
                      <p className="mt-2 whitespace-pre-wrap text-foreground">{item.disputeReason}</p>
                      {item.method === "VIRTUAL_ACCOUNT" && !item.refundAccountRegistered && (
                        <p className="mt-2 text-destructive">구매자가 환불 계좌를 등록해야 환불할 수 있습니다.</p>
                      )}
                    </div>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={() => handleResolve(item, "REFUNDED")}
                        disabled={!canEdit || busy || (item.method === "VIRTUAL_ACCOUNT" && !item.refundAccountRegistered)}
                        className={SMALL_BUTTON}
                      >
                        환불
                      </button>
                      <button type="button" onClick={() => handleResolve(item, "CONFIRMED")} disabled={!canEdit || busy} className={SMALL_BUTTON}>
                        구매확정 처리
                      </button>
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          </section>
        )
      )}

      {/* 정산 목록 */}
      <section className="rounded-card border border-line-2 bg-surface p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-sm font-semibold text-foreground">정산 목록</h2>
          <div className="flex gap-1 rounded-btn border border-line p-1">
            {FILTERS.map((filter) => (
              <button
                key={filter.label}
                type="button"
                aria-pressed={status === filter.value}
                onClick={() => {
                  setStatus(filter.value);
                  setPage(0);
                }}
                className={`rounded-chip px-3 py-1.5 text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary ${
                  status === filter.value ? "bg-accent text-accent-foreground" : "text-muted-foreground hover:text-foreground"
                }`}
              >
                {filter.label}
              </button>
            ))}
          </div>
        </div>

        {settlements.isError ? (
          <p role="alert" className="py-6 text-center text-xs text-destructive">
            정산 목록을 불러오는 데 실패했습니다.
          </p>
        ) : settlements.isLoading ? (
          <div className="mt-4 h-24 animate-pulse rounded-field bg-muted" />
        ) : items.length === 0 ? (
          <p className="py-6 text-center text-xs text-muted-foreground">정산 내역이 없습니다.</p>
        ) : (
          <div className="mt-4 overflow-x-auto">
            <table className="w-full min-w-[760px] text-left text-xs">
              <thead className="text-muted-foreground">
                <tr className="border-b border-line-2">
                  <th scope="col" className="py-2 pr-3 font-medium">판매자</th>
                  <th scope="col" className="py-2 pr-3 font-medium">구매확정 기간</th>
                  <th scope="col" className="py-2 pr-3 text-right font-medium">결제액</th>
                  <th scope="col" className="py-2 pr-3 text-right font-medium">수수료</th>
                  <th scope="col" className="py-2 pr-3 text-right font-medium">지급액</th>
                  <th scope="col" className="py-2 pr-3 font-medium">상태</th>
                  <th scope="col" className="py-2 font-medium">처리</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id} className="border-b border-line-2 last:border-0">
                    <td className="py-3 pr-3 text-foreground">
                      <p className="font-medium">{item.sellerName || `판매자 #${item.sellerId}`}</p>
                      <p className="tabular text-muted-foreground">
                        #{item.id} · 결제 {item.paymentCount}건
                      </p>
                    </td>
                    <td className="py-3 pr-3 tabular text-muted-foreground">
                      {item.periodStart} ~ {item.periodEnd}
                    </td>
                    <td className="py-3 pr-3 text-right tabular text-foreground">{won(item.totalAmount)}</td>
                    <td className="py-3 pr-3 text-right tabular text-foreground">{won(item.commissionAmount)}</td>
                    <td className="py-3 pr-3 text-right font-bold tabular text-foreground">{won(item.netAmount)}</td>
                    <td className="py-3 pr-3 text-foreground">
                      {STATUS_LABELS[item.status]}
                      {item.status === "FAILED" && item.payoutFailureReason && (
                        <p className="mt-0.5 text-destructive">{item.payoutFailureReason}</p>
                      )}
                    </td>
                    <td className="py-3">
                      {item.status === "PENDING" || item.status === "FAILED" ? (
                        item.payoutAccountRegistered ? (
                          <button type="button" onClick={() => handleProcess(item)} disabled={!canEdit || busy} className={SMALL_BUTTON}>
                            {item.status === "FAILED" ? "다시 지급" : "지급 처리"}
                          </button>
                        ) : (
                          <span className="text-muted-foreground">정산 계좌 없음</span>
                        )
                      ) : item.status === "PAYING" ? (
                        <button type="button" onClick={() => handleSync(item)} disabled={!canEdit || busy} className={SMALL_BUTTON}>
                          결과 확인
                        </button>
                      ) : item.platformInvoiceNum ? (
                        <span className="text-muted-foreground">계산서 발행됨</span>
                      ) : item.platformInvoiceStatus === "ISSUING" ? (
                        <span className="text-muted-foreground">계산서 발행 중</span>
                      ) : item.commissionAmount === 0 ? (
                        <span className="text-muted-foreground">수수료 없음</span>
                      ) : item.sellerBusinessType === "INDIVIDUAL" ? (
                        <span className="text-muted-foreground">개인 판매자 (계산서 없음)</span>
                      ) : (
                        <button type="button" onClick={() => handleIssue(item)} disabled={!canEdit || busy} className={SMALL_BUTTON}>
                          {item.platformInvoiceStatus === "FAILED" ? "세금계산서 다시 발행" : "세금계산서 발행"}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {total > PAGE_SIZE && (
          <div className="mt-4 flex items-center justify-center gap-3 text-xs text-muted-foreground">
            <button type="button" onClick={() => setPage(page - 1)} disabled={page === 0} className={SMALL_BUTTON}>
              이전
            </button>
            <span className="tabular">
              {page + 1} / {Math.ceil(total / PAGE_SIZE)}
            </span>
            <button type="button" onClick={() => setPage(page + 1)} disabled={(page + 1) * PAGE_SIZE >= total} className={SMALL_BUTTON}>
              다음
            </button>
          </div>
        )}
      </section>

      {/* 수수료 설정 */}
      <section className="rounded-card border border-line-2 bg-surface p-5">
        <h2 className="text-sm font-semibold text-foreground">수수료 설정</h2>
        {commission.data ? (
          <CommissionForm key={commission.data.effectiveFrom ?? "default"} settings={commission.data} canEdit={canEdit} update={updateCommission} />
        ) : commission.isError ? (
          <p role="alert" className="mt-4 text-xs text-destructive">
            수수료 설정을 불러오는 데 실패했습니다.
          </p>
        ) : (
          <div className="mt-4 h-20 animate-pulse rounded-field bg-muted" />
        )}
      </section>

      {/* 세금계산서 */}
      <section className="rounded-card border border-line-2 bg-surface p-5">
        <h2 className="text-sm font-semibold text-foreground">최근 세금계산서</h2>
        <div className="mt-4 space-y-2">
          {invoices.isError ? (
            <p role="alert" className="text-xs text-destructive">
              세금계산서를 불러오는 데 실패했습니다.
            </p>
          ) : invoices.isLoading ? (
            <div className="h-12 animate-pulse rounded-field bg-muted" />
          ) : (invoices.data?.items ?? []).length === 0 ? (
            <p className="py-6 text-center text-xs text-muted-foreground">발행된 세금계산서가 없습니다.</p>
          ) : (
            (invoices.data?.items ?? []).map((invoice) => (
              <div key={invoice.id} className="flex flex-wrap items-start justify-between gap-3 rounded-field bg-field px-3 py-2.5 text-xs">
                <div>
                  <p className="font-medium tabular text-foreground">
                    {invoice.ntsConfirmNum ?? (invoice.status === "FAILED" ? "발행 실패" : "발행 중")}
                  </p>
                  <p className="mt-0.5 text-muted-foreground">
                    {INVOICE_MODES[invoice.issuerType]} ·{" "}
                    {invoice.paymentId ? `결제 #${invoice.paymentId}` : `정산 #${invoice.settlementId}`}
                    {invoice.provider === "sandbox" && " · 테스트 발행(국세청 미전송)"}
                  </p>
                  {invoice.status !== "ISSUED" && invoice.providerMessage && (
                    <p className={`mt-0.5 ${invoice.status === "FAILED" ? "text-destructive" : "text-muted-foreground"}`}>
                      {invoice.providerMessage}
                    </p>
                  )}
                  {invoice.status === "ISSUING" && (
                    <button type="button" onClick={() => handleSyncInvoice(invoice)} disabled={!canEdit || busy} className={`mt-2 ${SMALL_BUTTON}`}>
                      발행 결과 확인
                    </button>
                  )}
                </div>
                <div className="text-right tabular">
                  <p className="font-bold text-foreground">{won(invoice.totalAmount)}</p>
                  <p className="mt-0.5 text-muted-foreground">
                    공급가액 {won(invoice.supplyAmount)} · 부가세 {won(invoice.vatAmount)}
                  </p>
                </div>
              </div>
            ))
          )}
        </div>
      </section>
    </div>
  );
}
