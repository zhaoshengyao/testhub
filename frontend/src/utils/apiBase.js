const trimTrailingSlash = (value) => value.replace(/\/+$/, '')

export const getApiBase = () => {
  const configured = (import.meta.env.VITE_API_BASE_URL || '/api').trim()
  if (!configured) {
    return '/api'
  }

  if (/^https?:\/\//i.test(configured)) {
    return trimTrailingSlash(configured)
  }

  if (typeof window === 'undefined') {
    return trimTrailingSlash(configured.startsWith('/') ? configured : `/${configured}`)
  }

  const normalizedPath = configured.startsWith('/') ? configured : `/${configured}`
  return `${window.location.origin}${trimTrailingSlash(normalizedPath)}`
}

export const getUiAutomationApiBase = () => `${getApiBase()}/ui-automation`
