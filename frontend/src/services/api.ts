const configuredApiBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim()
const isHostedRenderApp = window.location.hostname.endsWith('.onrender.com')

// The hosted application must always write through its own Render API. This
// prevents a stale build-time variable from ever redirecting financial writes
// to localhost or to another deployment.
const API_BASE_URL = isHostedRenderApp
  ? '/api/v1'
  : configuredApiBaseUrl || '/api/v1'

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
  const csrf = document.cookie.split('; ').find(value => value.startsWith('__Host-wealthos-csrf='))?.split('=')[1]
  const method = options?.method?.toUpperCase() ?? 'GET'
  const timeoutMs = endpoint.startsWith('/investing/market-prices/update') ? 45_000 : method === 'GET' ? 15_000 : 30_000
  const controller = new AbortController()
  const callerSignal = options?.signal
  let timedOut = false
  const timeout = window.setTimeout(() => {
    timedOut = true
    controller.abort()
  }, timeoutMs)
  const abortFromCaller = () => controller.abort(callerSignal?.reason)
  if (callerSignal?.aborted) abortFromCaller()
  else callerSignal?.addEventListener('abort', abortFromCaller, { once: true })

  try {
    const response = await fetch(
      `${API_BASE_URL}${endpoint}`,
      {
        ...options,
        headers: {
          'Content-Type': 'application/json',
          ...(csrf ? { 'X-CSRF-Token': decodeURIComponent(csrf) } : {}),
          ...options?.headers,
        },
        credentials: 'same-origin',
        signal: controller.signal,
      },
    )

    if (!response.ok) {
      let message = `Request failed with status ${response.status}`

      try {
        const error = await response.json()
        const readable = readableErrorDetail(error.detail)
        if (readable) message = readable
      } catch {
        // Ignore invalid JSON responses
      }

      throw new Error(message)
    }

    if (response.status === 204) return undefined as T
    return (await response.json()) as T
  } catch (error) {
    if (timedOut) {
      throw new Error(method === 'GET'
        ? 'The service took too long to respond. The page is still available; try again shortly.'
        : 'The request timed out. Check the result before submitting it again.', { cause: error })
    }
    throw error
  } finally {
    window.clearTimeout(timeout)
    callerSignal?.removeEventListener('abort', abortFromCaller)
  }
}

export function apiGet<T>(
  endpoint: string,
) {
  return request<T>(endpoint)
}

export function apiPost<T>(
  endpoint: string,
  body: unknown,
) {
  return request<T>(endpoint, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export function apiPut<T>(
  endpoint: string,
  body: unknown,
) {
  return request<T>(endpoint, {
    method: 'PUT',
    body: JSON.stringify(body),
  })
}

export function apiDelete(
  endpoint: string,
) {
  return request<void>(endpoint, {
    method: 'DELETE',
  })
}

export function apiPatch<T>(endpoint: string, body: unknown = {}) {
  return request<T>(endpoint, { method: 'PATCH', body: JSON.stringify(body) })
}
