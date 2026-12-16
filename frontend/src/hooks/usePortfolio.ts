import { useCallback, useEffect, useState } from 'react'

import { getPortfolioSummary } from '../services/portfolioService'
import { getApiCacheGeneration } from '../services/api'
import type { PortfolioSummary } from '../types/portfolio'

const portfolioCache = new Map<string, { value: PortfolioSummary; loadedAt: number; generation: number }>()
const pendingPortfolios = new Map<string, Promise<PortfolioSummary>>()
const portfolioCacheDuration = 30_000

function loadPortfolio(portfolioId: number | 'consolidated', force = false) {
  const key = String(portfolioId)
  const cached = portfolioCache.get(key)
  const currentGeneration = getApiCacheGeneration()
  if (!force && cached && cached.generation === currentGeneration && Date.now() - cached.loadedAt < portfolioCacheDuration) return Promise.resolve(cached.value)
  const pending = pendingPortfolios.get(key)
  if (pending) return pending
  const requestGeneration = currentGeneration
  const request = getPortfolioSummary(portfolioId).then(async value => {
    if (requestGeneration !== getApiCacheGeneration()) value = await getPortfolioSummary(portfolioId)
    portfolioCache.set(key, { value, loadedAt: Date.now(), generation: getApiCacheGeneration() })
    return value
  }).finally(() => {
    if (pendingPortfolios.get(key) === request) pendingPortfolios.delete(key)
  })
  pendingPortfolios.set(key, request)
  return request
}

export function usePortfolio(
  portfolioId: number | 'consolidated' | null,
) {
  const cachedEntry = portfolioId === null ? null : portfolioCache.get(String(portfolioId))
  const cached = cachedEntry?.generation === getApiCacheGeneration() ? cachedEntry.value : null
  const [data, setData] =
    useState<PortfolioSummary | null>(cached)

  const [loading, setLoading] =
    useState(!cached)

  const [error, setError] =
    useState<string | null>(null)
  const refresh = useCallback(async (force = true) => {
    if (portfolioId === null) {
      setData(null)
      setLoading(false)
      return
    }
    if (portfolioCache.get(String(portfolioId))?.generation !== getApiCacheGeneration()) setLoading(true)
    setError(null)
    try {
      setData(await loadPortfolio(portfolioId, force))
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : 'Unable to load portfolio.')
    } finally {
      setLoading(false)
    }
  }, [portfolioId])

  useEffect(() => {
    let active = true
    if (portfolioId === null) {
      setData(null)
      setLoading(false)
      return () => { active = false }
    }
    const freshCached = portfolioCache.get(String(portfolioId))
    if (freshCached && freshCached.generation === getApiCacheGeneration() && Date.now() - freshCached.loadedAt < portfolioCacheDuration) {
      setData(freshCached.value)
      setError(null)
      setLoading(false)
      return () => { active = false }
    }
    setLoading(true)
    void loadPortfolio(portfolioId).then(value => {
      if (active) { setData(value); setError(null) }
    }).catch(requestError => {
      if (active) setError(requestError instanceof Error ? requestError.message : 'Unable to load portfolio.')
    }).finally(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [portfolioId])

  useEffect(() => {
    const refreshAfterDailyUpdate = () => { void refresh(true) }
    window.addEventListener('wealthos-data-refreshed', refreshAfterDailyUpdate)
    return () => window.removeEventListener('wealthos-data-refreshed', refreshAfterDailyUpdate)
  }, [refresh])

  return {
    data,
    loading,
    error,
    refresh,
  }
}
