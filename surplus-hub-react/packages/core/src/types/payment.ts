export type PaymentStatus =
  | "PENDING"
  | "WAITING_DEPOSIT"
  | "ESCROW_HELD"
  | "DELIVERED"
  | "CONFIRMED"
  | "SETTLED"
  | "DISPUTED"
  | "CANCELLED"
  | "REFUNDED";

/** 구매자가 고를 수 있는 결제수단. 서버 PAYMENT_METHODS와 같은 값이다. */
export type PaymentMethod = "TRANSFER" | "VIRTUAL_ACCOUNT" | "CARD";
export type DeliveryType = "DIRECT" | "DELIVERY";

export interface PaymentConfig {
  /** false면 결제 화면을 열지 않고 기존 직거래 흐름만 쓴다 */
  enabled: boolean;
  /** 일부 판매자나 금액에만 열었다. 거래마다 쓸 수 있는지는 Transaction.paymentAvailable을 본다 */
  limited?: boolean;
  mode: "sandbox" | "production";
  clientKey: string | null;
  methods: PaymentMethod[];
  directAutoConfirmDays: number;
  deliveryAutoConfirmDays: number;
}

export interface VirtualAccount {
  bankName: string;
  accountNumber: string;
  dueAt: string | null;
}

export interface Payment {
  id: number;
  transactionId: number;
  buyerId: number;
  sellerId: number;
  orderId: string;
  amount: number;
  commissionRate: number;
  commissionAmount: number;
  pgProvider: string;
  status: PaymentStatus;
  method: PaymentMethod | "OTHER" | null;
  /** 구매자 본인에게만 내려온다 */
  virtualAccount: VirtualAccount | null;
  refundAccountRegistered: boolean;
  materialTitle: string | null;
  buyerName: string | null;
  sellerName: string | null;
  deliveryType: DeliveryType | null;
  disputeReason: string | null;
  settlementId: number | null;
  paidAt: string | null;
  deliveredAt: string | null;
  autoConfirmDueAt: string | null;
  confirmedAt: string | null;
  settledAt: string | null;
  cancelledAt: string | null;
  createdAt: string | null;
}

export interface BankAccountInput {
  bankCode: string;
  accountNumber: string;
  holderName: string;
}

export type SellerBusinessType = "INDIVIDUAL" | "INDIVIDUAL_BUSINESS" | "CORPORATE";

export interface PayoutAccountInput extends BankAccountInput {
  businessType: SellerBusinessType;
  businessNumber?: string;
  companyName?: string;
  representativeName?: string;
  businessAddress?: string;
  phone: string;
}

/** 결제 전에 구매자에게 보여줄 판매자 정보. 개인 판매자는 유형만 내려온다. */
export interface SellerInfo {
  registered: boolean;
  businessType: SellerBusinessType | null;
  companyName: string | null;
  representativeName: string | null;
  businessNumber: string | null;
  businessAddress: string | null;
  phone: string | null;
}

/** 지급대행사(토스페이먼츠)의 판매자 심사 상태 */
export type PayoutSellerStatus = "APPROVAL_REQUIRED" | "PARTIALLY_APPROVED" | "KYC_REQUIRED" | "APPROVED";

export interface PayoutAccount {
  businessType: SellerBusinessType;
  businessNumber: string | null;
  companyName: string | null;
  representativeName: string | null;
  businessAddress: string | null;
  phone: string;
  bankCode: string;
  bankName: string;
  accountLast4: string;
  holderName: string;
  /** 지급대행에 아직 등록하지 않았으면 null */
  providerStatus?: PayoutSellerStatus | null;
  /** 지급대행이 계좌를 받아 주지 않은 이유 */
  providerError?: string | null;
  updatedAt: string | null;
}

export type DisputeResolution = "REFUNDED" | "CONFIRMED";

export type SettlementStatus = "PENDING" | "PAYING" | "COMPLETED" | "FAILED";
export type TaxInvoiceMode = "PLATFORM_COMMISSION" | "SELLER_DIRECT";
/** ISSUING은 국세청 승인번호를 기다리는 상태다 */
export type TaxInvoiceStatus = "ISSUING" | "ISSUED" | "FAILED";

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
  bankName?: string | null;
  /** 끝 4자리만 남긴 표시용 계좌번호 */
  accountNumber?: string | null;
  payoutAccountRegistered?: boolean;
  payoutRequestedAt?: string | null;
  payoutFailureReason?: string | null;
  processedBy?: number | null;
  processedAt?: string | null;
  createdAt?: string | null;
  /** 개인 판매자에게는 수수료 세금계산서를 발행하지 않는다 */
  sellerBusinessType?: SellerBusinessType | null;
  /** 가장 최근 플랫폼 수수료 세금계산서 요청의 상태 */
  platformInvoiceStatus?: TaxInvoiceStatus | null;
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
  failedCount?: number;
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
  /** 작성일자 */
  supplyDate?: string | null;
  /** 발행이 끝나야 있다 */
  ntsConfirmNum: string | null;
  provider: string;
  /** 실패 이유나 처리 상태 */
  providerMessage?: string | null;
  status: TaxInvoiceStatus;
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
