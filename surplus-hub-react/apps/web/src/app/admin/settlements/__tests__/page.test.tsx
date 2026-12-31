import { render, screen, fireEvent, act } from '@testing-library/react'
import AdminSettlementsPage from '../page'
import AdminLayout from '../../layout'
import * as core from '@repo/core'
import * as auth from '../../../../contexts/AuthContext'

jest.mock('@repo/core', () => ({
  useSettlements: jest.fn(),
  useSettlementSummary: jest.fn(),
  useCommissionSettings: jest.fn(),
  useTaxInvoices: jest.fn(),
  useAggregateSettlements: jest.fn(),
  useAutoConfirmPayments: jest.fn(),
  useProcessSettlement: jest.fn(),
  useSyncSettlement: jest.fn(),
  useIssueTaxInvoice: jest.fn(),
  usePaymentDisputes: jest.fn(),
  useResolvePaymentDispute: jest.fn(),
  useUpdateCommissionSettings: jest.fn(),
}))
jest.mock('../../../../contexts/AuthContext', () => ({ useAuth: jest.fn() }))

const MUTATIONS = [
  'useAggregateSettlements', 'useAutoConfirmPayments', 'useProcessSettlement', 'useIssueTaxInvoice',
  'useUpdateCommissionSettings', 'useResolvePaymentDispute', 'useSyncSettlement',
] as const
type Mutation = (typeof MUTATIONS)[number]
type Query = 'useSettlements' | 'useSettlementSummary' | 'useCommissionSettings' | 'useTaxInvoices' | 'usePaymentDisputes'

const mocked = core as unknown as Record<Mutation | Query, jest.Mock>
const BUTTONS = ['집계', '자동확정', '지급 처리', '세금계산서 발행', '수수료 저장']
const mutate = Object.fromEntries(MUTATIONS.map((name) => [name, jest.fn()])) as Record<Mutation, jest.Mock>

const settlement = (over: object) => ({
  id: 1, sellerId: 7, sellerName: '한양자재', periodStart: '2026-12-21', periodEnd: '2026-12-27',
  totalAmount: 1_000_000, commissionAmount: 35_000, netAmount: 965_000, paymentCount: 2, status: 'PENDING',
  payoutAccountRegistered: true, bankName: '신한은행', accountNumber: '****6789', ...over,
})

const signIn = (user: object) =>
  (auth.useAuth as jest.Mock).mockReturnValue({ user, isLoading: false, isSignedIn: true })

const query = (data: unknown) => ({ data, isLoading: false, isError: false })

beforeEach(() => {
  signIn({ id: '1', adminRole: 'ADMIN' })
  mocked.useSettlementSummary.mockReturnValue(query({
    unsettledCount: 3, unsettledAmount: 450_000, pendingCount: 1, pendingNetAmount: 965_000,
    completedCount: 2, completedNetAmount: 193_000, completedCommissionAmount: 7_000, disputedCount: 4,
  }))
  mocked.useSettlements.mockReturnValue(query({
    items: [
      settlement({}),
      settlement({ id: 2, sellerId: 8, sellerName: null, status: 'COMPLETED' }),
      settlement({ id: 3, status: 'COMPLETED', platformInvoiceNum: '202612300000000000000001' }),
      settlement({ id: 4, status: 'COMPLETED', commissionAmount: 0 }),
    ],
    total: 45,
  }))
  mocked.useCommissionSettings.mockReturnValue(query({
    rate: 3.5, minAmount: 0, settlementCycle: 'WEEKLY_THU', directAutoConfirmDays: 3,
    deliveryAutoConfirmDays: 7, taxInvoiceMode: 'PLATFORM_COMMISSION', effectiveFrom: null,
  }))
  mocked.useTaxInvoices.mockReturnValue(query({
    items: [{
      id: 1, settlementId: 3, issuerType: 'PLATFORM_COMMISSION', recipientUserId: 7, supplyAmount: 31_818,
      vatAmount: 3_182, totalAmount: 35_000, ntsConfirmNum: '202612300000000000000001', provider: 'sandbox',
      status: 'ISSUED', issuedAt: '2026-12-30T00:00:00Z',
    }],
    total: 1,
  }))
  mocked.usePaymentDisputes.mockReturnValue(query({ items: [], total: 0 }))
  for (const hook of MUTATIONS) {
    mutate[hook].mockReset()
    mocked[hook].mockReturnValue({ mutate: mutate[hook], isPending: false, isError: false, isSuccess: false })
  }
  window.confirm = jest.fn(() => true)
})

describe('Admin Settlements — 권한', () => {
  it.each([
    [{ adminRole: 'ADMIN' }], [{ adminRole: 'SUPER_ADMIN' }], [{ isSuperuser: true }],
  ])('enables every action for %j', (user) => {
    signIn(user)
    render(<AdminSettlementsPage />)
    BUTTONS.forEach((name) => expect(screen.getByRole('button', { name })).toBeEnabled())
  })

  it('is read-only for MODERATOR', () => {
    signIn({ adminRole: 'MODERATOR' })
    render(<AdminSettlementsPage />)
    BUTTONS.forEach((name) => expect(screen.getByRole('button', { name })).toBeDisabled())
    expect(screen.getByLabelText('수수료율 (%)')).toBeDisabled()
    expect(screen.getByText(/조회만 할 수 있습니다/)).toBeInTheDocument()
    expect(screen.getByText('450,000원')).toBeInTheDocument()
  })

  it('is reachable from the admin sidebar', () => {
    render(<AdminLayout>본문</AdminLayout>)
    expect(screen.getByRole('link', { name: '정산 관리' })).toHaveAttribute('href', '/admin/settlements')
  })
})

describe('Admin Settlements — 동작', () => {
  it('shows amounts and only offers the action each row allows', () => {
    render(<AdminSettlementsPage />)
    expect(screen.getByText('판매자 #8')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: '지급 처리' })).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: '세금계산서 발행' })).toHaveLength(1)
    expect(screen.getByText('계산서 발행됨')).toBeInTheDocument()
    expect(screen.getByText('수수료 없음')).toBeInTheDocument()
    expect(screen.getByText(/국세청 미전송/)).toBeInTheDocument()
  })

  it('processes and issues against the right settlement', () => {
    render(<AdminSettlementsPage />)
    fireEvent.click(screen.getByRole('button', { name: '지급 처리' }))
    expect(mutate.useProcessSettlement.mock.calls[0]?.[0]).toBe(1)
    fireEvent.click(screen.getByRole('button', { name: '세금계산서 발행' }))
    expect(mutate.useIssueTaxInvoice.mock.calls[0]?.[0]).toEqual({ issuerType: 'PLATFORM_COMMISSION', settlementId: 2 })
  })

  it('does nothing when the confirmation is dismissed', () => {
    window.confirm = jest.fn(() => false)
    render(<AdminSettlementsPage />)
    BUTTONS.forEach((name) => fireEvent.click(screen.getByRole('button', { name })))
    expect(window.confirm).toHaveBeenCalledTimes(BUTTONS.length)
    Object.values(mutate).forEach((fn) => expect(fn).not.toHaveBeenCalled())
  })

  it('reports results and backend errors', () => {
    render(<AdminSettlementsPage />)
    fireEvent.click(screen.getByRole('button', { name: '집계' }))
    act(() => mutate.useAggregateSettlements.mock.calls[0]?.[1].onSuccess({ items: [], total: 0 }))
    expect(screen.getByRole('status')).toHaveTextContent('집계할 결제가 없습니다.')

    fireEvent.click(screen.getByRole('button', { name: '지급 처리' }))
    const error = { response: { data: { detail: '이미 지급 처리된 정산입니다' } } }
    act(() => mutate.useProcessSettlement.mock.calls[0]?.[1].onError(error))
    expect(screen.getByRole('alert')).toHaveTextContent('이미 지급 처리된 정산입니다')
  })

  it('submits commission settings as numbers', () => {
    render(<AdminSettlementsPage />)
    fireEvent.change(screen.getByLabelText('수수료율 (%)'), { target: { value: '4.25' } })
    fireEvent.click(screen.getByRole('button', { name: '수수료 저장' }))
    expect(mutate.useUpdateCommissionSettings).toHaveBeenCalledWith({
      rate: 4.25, minAmount: 0, directAutoConfirmDays: 3, deliveryAutoConfirmDays: 7, taxInvoiceMode: 'PLATFORM_COMMISSION',
    })
  })

  it('asks for the payout account and explains each payout state', () => {
    mocked.useSettlements.mockReturnValue(query({
      items: [
        settlement({}),
        settlement({ id: 5, status: 'FAILED', payoutFailureReason: '계좌 오류' }),
        settlement({ id: 6, status: 'PAYING' }),
        settlement({ id: 7, payoutAccountRegistered: false }),
      ],
      total: 4,
    }))
    render(<AdminSettlementsPage />)
    expect(screen.getByText('계좌 오류')).toBeInTheDocument()
    expect(screen.getByText('정산 계좌 없음')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '다시 지급' }))
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining('신한은행 ****6789'))
    act(() => mutate.useProcessSettlement.mock.calls[0]?.[1].onSuccess({ id: 5, status: 'PAYING' }))
    expect(screen.getByRole('status')).toHaveTextContent('정산 #5 지급을 요청했습니다')

    fireEvent.click(screen.getByRole('button', { name: '결과 확인' }))
    const [id, { onSuccess, onError }] = mutate.useSyncSettlement.mock.calls[0]!
    expect(id).toBe(6)
    act(() => onSuccess({ id: 6, status: 'PAYING' }))
    expect(screen.getByRole('status')).toHaveTextContent('정산 #6 아직 지급 중입니다')
    act(() => onSuccess({ id: 6, status: 'FAILED', payoutFailureReason: '해지 계좌' }))
    expect(screen.getByRole('status')).toHaveTextContent('정산 #6 지급에 실패했습니다. 해지 계좌')
    act(() => onSuccess({ id: 6, status: 'COMPLETED' }))
    expect(screen.getByRole('status')).toHaveTextContent('정산 #6 지급을 완료했습니다')
    act(() => onError({ response: { data: { detail: '토스 응답이 없습니다' } } }))
    expect(screen.getByRole('alert')).toHaveTextContent('토스 응답이 없습니다')
  })

  it('resolves disputes and blocks a refund without a refund account', () => {
    const dispute = {
      id: 11, materialTitle: 'H빔', amount: 10_000, buyerId: 1, sellerId: 2, disputeReason: '파손', method: 'TRANSFER',
    }
    mocked.usePaymentDisputes.mockReturnValue(query({
      items: [dispute, { ...dispute, id: 12, method: 'VIRTUAL_ACCOUNT', refundAccountRegistered: false }], total: 2,
    }))
    render(<AdminSettlementsPage />)
    const refunds = screen.getAllByRole('button', { name: '환불' })
    expect(refunds[1]).toBeDisabled()
    fireEvent.click(refunds[0]!)
    expect(mutate.useResolvePaymentDispute.mock.calls[0]?.[0]).toEqual({ id: 11, resolution: 'REFUNDED' })
    fireEvent.click(screen.getAllByRole('button', { name: '구매확정 처리' })[1]!)
    expect(mutate.useResolvePaymentDispute.mock.calls[1]?.[0]).toEqual({ id: 12, resolution: 'CONFIRMED' })
  })

  it('filters by status from the first page', () => {
    render(<AdminSettlementsPage />)
    fireEvent.click(screen.getByRole('button', { name: '다음' }))
    expect(mocked.useSettlements).toHaveBeenLastCalledWith({ status: undefined, skip: 20, limit: 20 })
    fireEvent.click(screen.getByRole('button', { name: '지급 대기' }))
    expect(mocked.useSettlements).toHaveBeenLastCalledWith({ status: 'PENDING', skip: 0, limit: 20 })
  })
})
