import type { BalanceItem, FinancialSummary } from '../services/accountingService'

export function nonMarketAssetBreakdown(financial: FinancialSummary): BalanceItem[] {
  const accounts = financial.asset_breakdown.filter(({ code }) => code < 1310 || code > 1390 || code === 1380)
  const retainedOtherInvestments = Number(financial.alternative_book_balance_in_other_investments ?? 0)
  if (retainedOtherInvestments > 0) {
    accounts.push({ code: 1390, name: 'Other Investments', balance: retainedOtherInvestments })
  }
  return accounts
}

export function marketInvestmentBookBalance(financial: FinancialSummary): number {
  const marketAccounts = (accounts: BalanceItem[]) => accounts
    .filter(({ code }) => code >= 1310 && code <= 1390 && code !== 1380)
    .reduce((total, { balance }) => total + Number(balance), 0)

  return marketAccounts(financial.asset_breakdown) - marketAccounts(financial.liability_breakdown)
    - Number(financial.alternative_book_balance_in_other_investments ?? 0)
}
