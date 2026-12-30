import { useState, type FormEvent } from 'react'
import { apiPost } from '../services/api'
import { usePortfolios } from '../hooks/usePortfolios'
import OperationForm from './OperationForm'

type Closing = {
  portfolio_id: number
  date: string
  cash_balance: string
  expected_market: string
  positions: unknown[]
}

export default function StatementSnapshotOperation() {
  const { portfolios } = usePortfolios()
  const [rows, setRows] = useState<Closing[]>([])
  const [statementText, setStatementText] = useState('')
  const [saving, setSaving] = useState(false)
  const [status, setStatus] = useState('')

  async function readStatement(file?: File) {
    if (!file) return
    try {
      const content = await file.text()
      setStatementText(content)
      preview(content)
    } catch {
      setStatus('Could not read the statement snapshot file.')
    }
  }

  function preview(content: string) {
    setRows([])
    setStatus('')
    try {
      const data: Closing[] = JSON.parse(content)
      if (!Array.isArray(data) || !data.length || data.some(row => !row?.date || !row.portfolio_id || !Array.isArray(row.positions))) {
        throw new Error('Select a statement snapshot file with a portfolio, date and holdings for each closing.')
      }
      setRows(data)
    } catch (error) {
      setStatus(error instanceof Error ? error.message : 'Could not read the statement snapshot file.')
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault()
    if (!rows.length || saving) return
    setSaving(true)
    setStatus('')
    try {
      const saved = await apiPost<Closing[]>('/portfolios/statement-snapshots', rows)
      setStatus(`${saved.length} statement snapshots saved successfully.`)
      setRows([])
    } catch (error) {
      setStatus(error instanceof Error ? error.message : 'Could not save the statement snapshots.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <OperationForm title="Historical statement snapshots" onSubmit={save}>
      <label>Statement snapshot file <input type="file" accept=".json,application/json" onChange={event => void readStatement(event.target.files?.[0])} /></label>
      <label>Statement snapshot data <textarea rows={5} value={statementText} onChange={event => {
        setStatementText(event.target.value)
        setRows([])
      }} /></label>
      <button type="button" disabled={!statementText.trim() || saving} onClick={() => preview(statementText)}>Preview statement snapshots</button>
      {!!rows.length && (
        <table>
          <thead><tr><th>Portfolio</th><th>Closing date</th><th>Cash</th><th>Market value</th><th>Holdings</th></tr></thead>
          <tbody>{rows.map(row => (
            <tr key={`${row.portfolio_id}-${row.date}`}>
              <td>{portfolios.find(portfolio => portfolio.id === row.portfolio_id)?.name ?? row.portfolio_id}</td>
              <td>{row.date}</td><td>{row.cash_balance}</td><td>{row.expected_market}</td><td>{row.positions.length}</td>
            </tr>
          ))}</tbody>
        </table>
      )}
      <p role="status">{status}</p>
      <button type="submit" disabled={saving || !rows.length}>Save historical snapshots</button>
    </OperationForm>
  )
}
