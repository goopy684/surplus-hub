import { useMutation, useQuery, useQueryClient, UseMutationResult, UseQueryResult } from "@tanstack/react-query";
import {
  cancelPayment,
  confirmPayment,
  confirmPurchase,
  deliverPayment,
  fetchMyPayments,
  fetchPayment,
  fetchPaymentConfig,
  fetchPayoutAccount,
  fetchSellerInfo,
  openPaymentDispute,
  preparePayment,
  savePayoutAccount,
  setRefundAccount,
  simulateSandboxDeposit,
} from "../api";
import type { MyPaymentsParams } from "../api";
import {
  BankAccountInput,
  DeliveryType,
  PaginationMeta,
  Payment,
  PaymentConfig,
  PayoutAccount,
  PayoutAccountInput,
  SellerInfo,
} from "../types";

const ROOT = ["payments"] as const;

export const paymentKeys = {
  all: ROOT,
  config: [...ROOT, "config"] as const,
  detail: (id: number) => [...ROOT, "detail", id] as const,
  payoutAccount: [...ROOT, "payoutAccount"] as const,
};

/** 결제가 열려 있는지는 자주 바뀌지 않는다. 못 불러오면 undefined라 결제 버튼이 보이지 않는다. */
export const usePaymentConfig = (): UseQueryResult<PaymentConfig> =>
  useQuery<PaymentConfig>({ queryKey: paymentKeys.config, queryFn: fetchPaymentConfig, staleTime: 5 * 60 * 1000 });

export const useMyPayments = (
  params: MyPaymentsParams = {}
): UseQueryResult<{ data: Payment[]; meta?: PaginationMeta }> =>
  useQuery({ queryKey: [...ROOT, "mine", params], queryFn: () => fetchMyPayments(params) });

export const usePayment = (id: number): UseQueryResult<Payment> =>
  useQuery<Payment>({
    queryKey: paymentKeys.detail(id),
    queryFn: () => fetchPayment(id),
    enabled: id > 0,
    // 입금 확인은 서버가 웹훅으로 받으므로, 입금을 기다리는 동안만 다시 조회한다
    refetchInterval: (query) => (query.state.data?.status === "WAITING_DEPOSIT" ? 15_000 : false),
  });

export const useSellerInfo = (transactionId: number): UseQueryResult<SellerInfo> =>
  useQuery<SellerInfo>({
    queryKey: [...ROOT, "sellerInfo", transactionId],
    queryFn: () => fetchSellerInfo(transactionId),
    enabled: transactionId > 0,
  });

export const usePayoutAccount = (): UseQueryResult<PayoutAccount | null> =>
  useQuery<PayoutAccount | null>({ queryKey: paymentKeys.payoutAccount, queryFn: fetchPayoutAccount });

const usePaymentMutation = <TInput>(
  mutationFn: (input: TInput) => Promise<Payment>
): UseMutationResult<Payment, Error, TInput> => {
  const queryClient = useQueryClient();
  const refresh = () =>
    // 결제 상태는 거래·매물 목록에도 나타난다
    Promise.all(
      [[...ROOT, "mine"], ["myTransactions"], ["transaction"], ["materials"]].map((queryKey) =>
        queryClient.invalidateQueries({ queryKey })
      )
    );
  return useMutation<Payment, Error, TInput>({
    mutationFn,
    onSuccess: (payment) => {
      queryClient.setQueryData(paymentKeys.detail(payment.id), payment);
      void refresh();
    },
    // 409는 화면이 옛 상태라는 뜻이라 상세도 다시 읽는다
    onError: () => void queryClient.invalidateQueries({ queryKey: [...ROOT, "detail"] }),
  });
};

export const usePreparePayment = () => usePaymentMutation(preparePayment);
export const useConfirmPayment = () => usePaymentMutation(confirmPayment);
export const useCancelPayment = () => usePaymentMutation(cancelPayment);
export const useDeliverPayment = () =>
  usePaymentMutation((input: { id: number; deliveryType: DeliveryType }) => deliverPayment(input.id, input.deliveryType));
export const useConfirmPurchase = () => usePaymentMutation((id: number) => confirmPurchase(id));
export const useOpenPaymentDispute = () =>
  usePaymentMutation((input: { id: number; reason: string }) => openPaymentDispute(input.id, input.reason));
export const useSetRefundAccount = () =>
  usePaymentMutation((input: { id: number } & BankAccountInput) => {
    const { id, ...account } = input;
    return setRefundAccount(id, account);
  });
export const useSimulateSandboxDeposit = () => usePaymentMutation((id: number) => simulateSandboxDeposit(id));

export const useSavePayoutAccount = (): UseMutationResult<PayoutAccount, Error, PayoutAccountInput> => {
  const queryClient = useQueryClient();
  return useMutation<PayoutAccount, Error, PayoutAccountInput>({
    mutationFn: savePayoutAccount,
    onSuccess: (account) => queryClient.setQueryData(paymentKeys.payoutAccount, account),
  });
};
