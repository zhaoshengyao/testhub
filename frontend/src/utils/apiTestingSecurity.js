const SENSITIVE_PATTERNS = [
  'token',
  'authorization',
  'cookie',
  'password',
  'secret',
  'apikey',
  'api_key',
  'access_key',
  'refresh_token'
]

export const isSensitiveKey = (key) => {
  if (!key) return false
  const normalized = String(key).toLowerCase()
  return SENSITIVE_PATTERNS.some(pattern => normalized.includes(pattern))
}

export const maskString = (value) => {
  const text = String(value)
  if (text.length <= 8) return '***'
  return `${text.slice(0, 4)}***${text.slice(-4)}`
}

export const maskSensitiveData = (value, key = '') => {
  if (value === null || value === undefined) return value

  if (Array.isArray(value)) {
    return value.map(item => maskSensitiveData(item, key))
  }

  if (typeof value === 'object') {
    return Object.keys(value).reduce((result, currentKey) => {
      result[currentKey] = maskSensitiveData(value[currentKey], currentKey)
      return result
    }, {})
  }

  if (isSensitiveKey(key)) {
    return maskString(value)
  }

  return value
}

export const formatSensitiveUrl = (url) => {
  if (!url || typeof url !== 'string') return url || ''

  try {
    const parsed = new URL(url)
    parsed.searchParams.forEach((value, key) => {
      if (isSensitiveKey(key)) {
        parsed.searchParams.set(key, maskString(value))
      }
    })
    return parsed.toString()
  } catch (error) {
    return url.replace(
      /([?&]((token)|(access_token)|(refresh_token)|(apikey)|(api_key)|(authorization))=)([^&]+)/ig,
      (_, prefix) => `${prefix}***`
    )
  }
}

export const formatSensitiveJson = (value, fallback = '') => {
  if (value === null || value === undefined || value === '') return fallback

  try {
    return JSON.stringify(maskSensitiveData(value), null, 2)
  } catch (error) {
    return String(value)
  }
}
