const configuredApiBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim()
const isHostedRenderApp = window.location.hostname.endsWith('.onrender.com')

// The hosted application must always write through its own Render API. This
// prevents a stale build-time variable from ever redirecting financial writes
// to localhost or to another deployment.
const API_BASE_URL = isHostedRenderApp
  ? '/api/v1'
  : configuredApiBaseUrl || '/api/v1'

const getCache = new Map<string, { value: unknown; expiresAt: number }>()
const pendingGets = new Map<string, Promise<unknown>>()
const GET_CACHE_DURATION = 20_000
const TRANSIENT_RETRY_DELAYS = [450, 1_200]
let cacheGeneration = 0

class ResponseError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

const wait = (milliseconds: number) => new Promise<void>(resolve => window.setTimeout(resolve, milliseconds))

function clearGetCache() {
  cacheGeneration += 1
  getCache.clear()
  pendingGets.clear()
}

export function invalidateApiCache() {
  clearGetCache()
}

export function getApiCacheGeneration() {
  return cacheGeneration
}

function readableErrorDetail(detail: unknown): string | null {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    const messages = detail.map((item) => {
      if (!item || typeof item !== 'object') return null
      const error = item as { loc?: unknown[]; msg?: unknown }
      const field = error.loc?.filter((part) => part !== 'body').at(-1)
      const message = typeof error.msg === 'string' ? error.msg : null
      if (!message) return null
      return field ? `${String(field).replaceAll('_', ' ')}: ${message}` : message
    }).filter((item): item is string => Boolean(item))
    return messages.length ? messages.join(' · ') : null
  }
  if (detail && typeof detail === 'object') {
    const value = detail as { message?: unknown; msg?: unknown }
    if (typeof value.message === 'string') return value.message
    if (typeof value.msg === 'string') return value.msg
  }
  return null
}

async function request<T>(
  endpoint: string,
  options?: RequestInit,
): Promise<T> {
  const method = options?.method?.toUpperCase() ?? 'GET'
  const callerSignal = options?.signal
  const attempts = method === 'GET' ? TRANSIENT_RETRY_DELAYS.length + 1 : 1

  for (let attempt = 0; attempt < attempts; attempt += 1) {
    const csrf = document.cookie.split('; ').find(value => value.startsWith('__Host-wealthos-csrf='))?.split('=')[1]
    const timeoutMs = endpoint.startsWith('/investing/market-prices/update') ? 45_000 : method === 'GET' ? 20_000 : 30_000
    const controller = new AbortController()
    let timedOut = false
    const timeout = window.setTimeout(() => {
      timedOut = true
      controller.abort()
    }, timeoutMs)
    const abortFromCaller = () => controller.abort(callerSignal?.reason)
    if (callerSignal?.aborted) abortFromCaller()
    else callerSignal?.addEventListener('abort', abortFromCaller, { once: true })

    try {
      const response = await fetch(`${API_BASE_URL}${endpoint}`, {
        ...options,
        headers: {
          'Content-Type': 'application/json',
          ...(csrf ? { 'X-CSRF-Token': decodeURIComponent(csrf) } : {}),
          ...options?.headers,
        },
        credentials: 'same-origin',
        signal: controller.signal,
      })

      if (!response.ok) {
        let message = `Request failed with status ${response.status}`
        try {
          const error = await response.json()
          const readable = readableErrorDetail(error.detail)
          if (readable) message = readable
        } catch {
          // Ignore invalid JSON responses.
        }
        throw new ResponseError(message, response.status)
      }

      if (response.status === 204) return undefined as T
      return (await response.json()) as T
    } catch (error) {
      const transientStatus = error instanceof ResponseError && [429, 502, 503, 504].includes(error.status)
      const transientNetworkFailure = method === 'GET' && !(error instanceof ResponseError) && !callerSignal?.aborted
      const canRetry = attempt < attempts - 1 && (transientStatus || transientNetworkFailure || timedOut)
      if (canRetry) {
        await wait(TRANSIENT_RETRY_DELAYS[attempt])
        continue
      }
      if (timedOut) {
        throw new Error(method === 'GET'
          ? 'The service took too long to respond. WealthOS retried automatically; try again shortly.'
          : 'The request timed out. Check the result before submitting it again.', { cause: error })
      }
      throw error
    } finally {
      window.clearTimeout(timeout)
      callerSignal?.removeEventListener('abort', abortFromCaller)
    }
  }

  throw new Error('Unable to complete the request.')
}

export function apiGet<T>(
  endpoint: string,
) {
  const cached = getCache.get(endpoint)
  if (cached && cached.expiresAt > Date.now()) return Promise.resolve(cached.value as T)
  if (cached) getCache.delete(endpoint)
  const pending = pendingGets.get(endpoint)
  if (pending) return pending as Promise<T>
  const requestGeneration = cacheGeneration
  const promise = request<T>(endpoint).then(value => {
    if (requestGeneration === cacheGeneration) {
      getCache.set(endpoint, { value, expiresAt: Date.now() + GET_CACHE_DURATION })
    }
    return value
  }).finally(() => {
    if (pendingGets.get(endpoint) === promise) pendingGets.delete(endpoint)
  })
  pendingGets.set(endpoint, promise)
  return promise
}

async function mutation<T>(endpoint: string, options: RequestInit) {
  const value = await request<T>(endpoint, options)
  clearGetCache()
  return value
}

export function apiPost<T>(
  endpoint: string,
  body: unknown,
) {
  return mutation<T>(endpoint, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function apiPut<T>(
  endpoint: string,
  body: unknown,
) {
  return mutation<T>(endpoint, {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export function apiDelete(
  endpoint: string,
) {
  return mutation<void>(endpoint, {
    method: 'DELETE',
  })
}

export function apiPatch<T>(endpoint: string, body: unknown = {}) {
  return mutation<T>(endpoint, { method: 'PATCH', body: JSON.stringify(body) })
}
