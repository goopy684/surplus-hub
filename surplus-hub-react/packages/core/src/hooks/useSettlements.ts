import { useMutation, useQuery, useQueryClient, UseMutationResult, UseQueryResult } from "@tanstack/react-query";
import {
  aggregateSettlements,
  autoConfirmPayments,
  fetchCommissionSettings,
  fetchSettlements,
  fetchSettlementSummary,
  fetchTaxInvoices,
  issueTaxInvoice,
  processSettlement,
  updateCommissionSettings,
} from "../api";
import type { SettlementListParams } from "../api";
import {
  AdminPage,
  CommissionSettings,
  CommissionSettingsUpdate,
  Settlement,
  SettlementSummary,
  TaxInvoice,
  TaxInvoiceIssueInput,
} from "../types";

// 목록·요약·수수료·계산서를 한 키 아래 두고, 변경이 성공하면 함께 무효화한다
const ROOT = ["admin", "settlements"] as const;

export const useSettlements = (params: SettlementListParams = {}): UseQueryResult<AdminPage<Settlement>> =>
  useQuery<AdminPage<Settlement>>({
    queryKey: [...ROOT, "list", params],
    queryFn: () => fetchSettlements(params),
  });

export const useSettlementSummary = (): UseQueryResult<SettlementSummary> =>
  useQuery<SettlementSummary>({ queryKey: [...ROOT, "summary"], queryFn: fetchSettlementSummary });

export const useCommissionSettings = (): UseQueryResult<CommissionSettings> =>
  useQuery<CommissionSettings>({ queryKey: [...ROOT, "commission"], queryFn: fetchCommissionSettings });

export const useTaxInvoices = (
  params: { skip?: number; limit?: number } = {}
): UseQueryResult<AdminPage<TaxInvoice>> =>
  useQuery<AdminPage<TaxInvoice>>({
    queryKey: [...ROOT, "taxInvoices", params],
    queryFn: () => fetchTaxInvoices(params),
  });

const useSettlementMutation = <TData, TInput>(
  mutationFn: (input: TInput) => Promise<TData>
): UseMutationResult<TData, Error, TInput> => {
  const queryClient = useQueryClient();
  return useMutation<TData, Error, TInput>({
    mutationFn,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ROOT }),
  });
};

export const useAggregateSettlements = () =>
  useSettlementMutation<AdminPage<Settlement>, void>(() => aggregateSettlements());

export const useAutoConfirmPayments = () =>
  useSettlementMutation<{ confirmedCount: number; paymentIds: number[] }, void>(() => autoConfirmPayments());

export const useProcessSettlement = () => useSettlementMutation<Settlement, number>((id) => processSettlement(id));

export const useUpdateCommissionSettings = () =>
  useSettlementMutation<CommissionSettings, CommissionSettingsUpdate>((body) => updateCommissionSettings(body));

export const useIssueTaxInvoice = () =>
  useSettlementMutation<TaxInvoice, TaxInvoiceIssueInput>((body) => issueTaxInvoice(body));
