import { apiClient, unwrapApiData } from "./client";
import {
  AdminPage,
  CommissionSettings,
  CommissionSettingsUpdate,
  Settlement,
  SettlementStatus,
  SettlementSummary,
  TaxInvoice,
  TaxInvoiceIssueInput,
} from "../types";

export interface SettlementListParams {
  status?: SettlementStatus;
  skip?: number;
  limit?: number;
}

export const fetchSettlements = async (params: SettlementListParams = {}): Promise<AdminPage<Settlement>> => {
  const response = await apiClient.get("/api/v1/admin/settlements", { params });
  return unwrapApiData<AdminPage<Settlement>>(response.data);
};

export const fetchSettlementSummary = async (): Promise<SettlementSummary> => {
  const response = await apiClient.get("/api/v1/admin/settlements/summary");
  return unwrapApiData<SettlementSummary>(response.data);
};

export const aggregateSettlements = async (): Promise<AdminPage<Settlement>> => {
  const response = await apiClient.post("/api/v1/admin/settlements/aggregate");
  return unwrapApiData<AdminPage<Settlement>>(response.data);
};

export const autoConfirmPayments = async (): Promise<{ confirmedCount: number; paymentIds: number[] }> => {
  const response = await apiClient.post("/api/v1/admin/settlements/auto-confirm");
  return unwrapApiData<{ confirmedCount: number; paymentIds: number[] }>(response.data);
};

export const processSettlement = async (id: number): Promise<Settlement> => {
  const response = await apiClient.post(`/api/v1/admin/settlements/${id}/process`);
  return unwrapApiData<Settlement>(response.data);
};

export const fetchCommissionSettings = async (): Promise<CommissionSettings> => {
  const response = await apiClient.get("/api/v1/admin/commission/settings");
  return unwrapApiData<CommissionSettings>(response.data);
};

export const updateCommissionSettings = async (body: CommissionSettingsUpdate): Promise<CommissionSettings> => {
  const response = await apiClient.put("/api/v1/admin/commission/settings", body);
  return unwrapApiData<CommissionSettings>(response.data);
};

export const fetchTaxInvoices = async (
  params: { skip?: number; limit?: number } = {}
): Promise<AdminPage<TaxInvoice>> => {
  const response = await apiClient.get("/api/v1/admin/tax-invoices", { params });
  return unwrapApiData<AdminPage<TaxInvoice>>(response.data);
};

export const issueTaxInvoice = async (body: TaxInvoiceIssueInput): Promise<TaxInvoice> => {
  const response = await apiClient.post("/api/v1/admin/tax-invoices/issue", body);
  return unwrapApiData<TaxInvoice>(response.data);
};
