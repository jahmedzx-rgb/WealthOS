export type ParsedOptionContract = {
  symbol: string
  underlying: string
  expiry: string
  optionType: 'CALL' | 'PUT'
  strike: number
  contractSize: 100
}

const optionSymbolPattern = /^([A-Z]{1,6})(\d{6})([CP])(\d{8})$/

export function parseOptionContractSymbol(value: string | null | undefined): ParsedOptionContract | null {
  const symbol = (value ?? '').trim().toUpperCase()
  const match = symbol.match(optionSymbolPattern)
  if (!match) return null
  const [, underlying, compactExpiry, optionCode, compactStrike] = match
  const year = Number(compactExpiry.slice(0, 2)) + 2000
  const month = compactExpiry.slice(2, 4)
  const day = compactExpiry.slice(4, 6)
  return {
    symbol,
    underlying,
    expiry: `${year}-${month}-${day}`,
    optionType: optionCode === 'C' ? 'CALL' : 'PUT',
    strike: Number(compactStrike) / 1000,
    contractSize: 100,
  }
}

export function optionContractFromTradeText(text: string): ParsedOptionContract | null {
  const symbol = text.match(/\bsymbol\s*[:=]\s*([A-Z0-9.^_-]+)/i)?.[1]
    ?? text.match(/\b(?:buy|sell)\s+order\s+for\s+([A-Z0-9.^_-]+)/i)?.[1]
  return parseOptionContractSymbol(symbol)
}

export function optionPremiumFromTradeText(text: string): number | null {
  const option = optionContractFromTradeText(text)
  if (!option) return null
  const quantity = Number(text.match(/(?:quantity|qty|كمية)\s*[:=]?\s*(\d+(?:\.\d+)?)/i)?.[1] ?? '')
  const price = Number(text.match(/(?:price|سعر)\s*[:=@]?\s*(\d+(?:\.\d+)?)/i)?.[1] ?? '')
  if (!Number.isFinite(quantity) || quantity <= 0 || !Number.isFinite(price) || price < 0) return null
  return quantity * price * option.contractSize
}

