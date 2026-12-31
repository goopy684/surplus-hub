import { PaginationMeta } from "./material";
import { PaymentStatus } from "./payment";

export interface TransactionCreate {
  material_id: number;
  /** 분할 구매 수량. 생략하면 매물 전체 수량. */
  quantity?: number;
  note?: string;
}

export interface Transaction {
  id: string;
  materialId: string;
  materialTitle?: string;
  sellerId: string;
  sellerName?: string;
  buyerId: string;
  buyerName?: string;
  price: number;
  quantity?: number;
  status: string;
  hasReviewed?: boolean;
  note?: string;
  createdAt: string;
  confirmedAt?: string;
  completedAt?: string;
  /** 이 거래의 가장 최근 안전결제. 없으면 직거래로 진행 중이다. */
  payment?: { id: number; status: PaymentStatus };
  /** false면 이 거래에는 안전결제를 열지 않았다 */
  paymentAvailable?: boolean;
}

export interface TransactionResponse {
  data: Transaction[];
  meta?: PaginationMeta;
}
