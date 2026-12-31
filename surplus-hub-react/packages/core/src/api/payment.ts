import { apiClient, unwrapApiData, unwrapApiMeta } from "./client";
import {
  AdminPage,
  BankAccountInput,
  CommissionSettings,
  CommissionSettingsUpdate,
  DeliveryType,
  DisputeResolution,
  PaginationMeta,
  Payment,
  PaymentConfig,
  PayoutAccount,
  PayoutAccountInput,
  SellerInfo,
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

/** 지급 중인 정산의 결과를 지급대행에 다시 확인한다 */
export const syncSettlement = async (id: number): Promise<Settlement> => {
  const response = await apiClient.post(`/api/v1/admin/settlements/${id}/sync`);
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

/** 발행 중인 세금계산서의 결과를 발행 서비스에 다시 확인한다 */
export const syncTaxInvoice = async (id: number): Promise<TaxInvoice> => {
  const response = await apiClient.post(`/api/v1/admin/tax-invoices/${id}/sync`);
  return unwrapApiData<TaxInvoice>(response.data);
};

// ─── 구매자·판매자 결제 ──────────────────────────────────────────────────────

const PAYMENTS = "/api/v1/payments";

const paymentFrom = (body: unknown): Payment => unwrapApiData<Payment>(body);

export const fetchPaymentConfig = async (): Promise<PaymentConfig> => {
  const response = await apiClient.get(`${PAYMENTS}/config`);
  return unwrapApiData<PaymentConfig>(response.data);
};

export interface MyPaymentsParams {
  role?: "buyer" | "seller";
  page?: number;
  limit?: number;
}

export const fetchMyPayments = async (
  params: MyPaymentsParams = {}
): Promise<{ data: Payment[]; meta?: PaginationMeta }> => {
  const response = await apiClient.get(`${PAYMENTS}/mine`, { params });
  return { data: unwrapApiData<Payment[]>(response.data) ?? [], meta: unwrapApiMeta(response.data) };
};

export const fetchPayment = async (id: number): Promise<Payment> =>
  paymentFrom((await apiClient.get(`${PAYMENTS}/${id}`)).data);

export const fetchSellerInfo = async (transactionId: number): Promise<SellerInfo> => {
  const response = await apiClient.get(`${PAYMENTS}/seller-info`, { params: { transactionId } });
  return unwrapApiData<SellerInfo>(response.data);
};

export const preparePayment = async (body: { transactionId: number; amount: number }): Promise<Payment> =>
  paymentFrom((await apiClient.post(`${PAYMENTS}/prepare`, body)).data);

export const confirmPayment = async (body: {
  orderId: string;
  paymentKey: string;
  amount: number;
}): Promise<Payment> => paymentFrom((await apiClient.post(`${PAYMENTS}/confirm`, body)).data);

export const cancelPayment = async (body: { orderId: string; reason: string }): Promise<Payment> =>
  paymentFrom((await apiClient.post(`${PAYMENTS}/cancel`, body)).data);

export const deliverPayment = async (id: number, deliveryType: DeliveryType): Promise<Payment> =>
  paymentFrom((await apiClient.post(`${PAYMENTS}/${id}/deliver`, { deliveryType })).data);

export const confirmPurchase = async (id: number): Promise<Payment> =>
  paymentFrom((await apiClient.post(`${PAYMENTS}/${id}/confirm-purchase`)).data);

export const openPaymentDispute = async (id: number, reason: string): Promise<Payment> =>
  paymentFrom((await apiClient.post(`${PAYMENTS}/${id}/dispute`, { reason })).data);

export const setRefundAccount = async (id: number, body: BankAccountInput): Promise<Payment> =>
  paymentFrom((await apiClient.put(`${PAYMENTS}/${id}/refund-account`, body)).data);

export const simulateSandboxDeposit = async (id: number): Promise<Payment> =>
  paymentFrom((await apiClient.post(`${PAYMENTS}/${id}/sandbox-deposit`)).data);

/** 아직 등록하지 않았으면 null */
export const fetchPayoutAccount = async (): Promise<PayoutAccount | null> => {
  const response = await apiClient.get(`${PAYMENTS}/payout-account`);
  return unwrapApiData<PayoutAccount | null>(response.data);
};

export const savePayoutAccount = async (body: PayoutAccountInput): Promise<PayoutAccount> => {
  const response = await apiClient.put(`${PAYMENTS}/payout-account`, body);
  return unwrapApiData<PayoutAccount>(response.data);
};

// ─── 관리자 분쟁 ─────────────────────────────────────────────────────────────

export const fetchPaymentDisputes = async (
  params: { skip?: number; limit?: number } = {}
): Promise<AdminPage<Payment>> => {
  const response = await apiClient.get("/api/v1/admin/payments/disputes", { params });
  return unwrapApiData<AdminPage<Payment>>(response.data);
};

export const resolvePaymentDispute = async (body: {
  id: number;
  resolution: DisputeResolution;
  note?: string;
}): Promise<Payment> => {
  const { id, ...rest } = body;
  return paymentFrom((await apiClient.post(`/api/v1/admin/payments/${id}/resolve-dispute`, rest)).data);
};
