import { apiPost } from './api'

type TransferRequest = {
  from_account_code: number
  to_account_code: number
  from_bank_account_id?: number
  closed_source_last4?: string
  closed_destination_last4?: string
  statement_reference?: string
  to_bank_account_id?: number
  from_investment_platform_id?: number
  to_investment_platform_id?: number
  from_portfolio_id?: number
  to_portfolio_id?: number
  imported_operation_id?: number
  amount: number
  transaction_date: string
  description: string
}

export async function transfer(
  request: TransferRequest,
) {
  return apiPost(
    '/accounting/transfer',
    request,
  )
}
