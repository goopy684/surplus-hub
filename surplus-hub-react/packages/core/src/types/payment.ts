export type SettlementStatus = "PENDING" | "COMPLETED";
export type TaxInvoiceMode = "PLATFORM_COMMISSION" | "SELLER_DIRECT";

export interface Settlement {
  id: number;
  sellerId: number;
  sellerName?: string | null;
  periodStart: string;
  periodEnd: string;
  totalAmount: number;
  commissionAmount: number;
  netAmount: number;
  paymentCount: number;
  status: SettlementStatus;
  processedBy?: number | null;
  processedAt?: string | null;
  createdAt?: string | null;
  /** 이미 발행된 플랫폼 수수료 세금계산서의 국세청 승인번호 */
  platformInvoiceNum?: string | null;
}

export interface SettlementSummary {
  unsettledCount: number;
  unsettledAmount: number;
  pendingCount: number;
  pendingNetAmount: number;
  completedCount: number;
  completedNetAmount: number;
  completedCommissionAmount: number;
  disputedCount: number;
}

export interface CommissionSettings {
  /** 수수료율(%) */
  rate: number;
  /** 최소 수수료(원) */
  minAmount: number;
  settlementCycle: string;
  directAutoConfirmDays: number;
  deliveryAutoConfirmDays: number;
  taxInvoiceMode: TaxInvoiceMode;
  effectiveFrom?: string | null;
}

export type CommissionSettingsUpdate = Partial<
  Pick<
    CommissionSettings,
    "rate" | "minAmount" | "directAutoConfirmDays" | "deliveryAutoConfirmDays" | "taxInvoiceMode"
  >
>;

export interface TaxInvoice {
  id: number;
  settlementId?: number | null;
  paymentId?: number | null;
  issuerType: TaxInvoiceMode;
  issuerUserId?: number | null;
  recipientUserId: number;
  supplyAmount: number;
  vatAmount: number;
  totalAmount: number;
  ntsConfirmNum: string;
  provider: string;
  status: string;
  issuedAt: string;
}

/** 플랫폼 수수료 계산서는 정산 단위, 판매자 계산서는 결제 단위로 발행한다. */
export type TaxInvoiceIssueInput =
  | { issuerType: "PLATFORM_COMMISSION"; settlementId: number }
  | { issuerType: "SELLER_DIRECT"; paymentId: number };

export interface AdminPage<T> {
  items: T[];
  total: number;
}
