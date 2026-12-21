import { reactive } from 'vue'

export const session = reactive({ user: null, epoch: 0 })
let requests = new AbortController()
const blobs = new Set()

export function clearSession() {
  const navigation = { ...window.history.state }
  delete navigation.opsChat
  window.history.replaceState(navigation, '')
  try {
    sessionStorage.removeItem('opsChatDraft.ops')
    sessionStorage.removeItem('opsChatDraft.tainan_1999')
  } catch { /* Storage can be disabled by browser settings. */ }
  session.epoch++
  requests.abort()
  requests = new AbortController()
  for (const url of blobs) URL.revokeObjectURL(url)
  blobs.clear()
  session.user = null
}

export function freeBlob(url) {
  if (blobs.delete(url)) URL.revokeObjectURL(url)
}

export async function syncIdentity() {
  const current = await api('/auth/me')
  if (session.user?.id === current.id && session.user?.version === current.version
    && Boolean(session.user.public_dispatch) === Boolean(current.public_dispatch)) return true
  clearSession()
  session.user = current
  return false
}

export async function api(path, options = {}) {
  const epoch = session.epoch
  const { body, raw, blob, ...rest } = options
  const response = await fetch('/api' + path, {
    credentials: 'same-origin', cache: 'no-store', signal: requests.signal,
    ...rest, headers: { ...(body && !raw ? { 'Content-Type': 'application/json' } : {}), ...rest.headers },
    body: body === undefined ? undefined : raw ? body : JSON.stringify(body),
  })
  const value = await (blob && response.ok ? response.blob() : response.text())
  if (epoch !== session.epoch) throw new DOMException('账号已切换', 'AbortError')
  if (!response.ok) {
    if (response.status === 401 && session.user) clearSession()
    let detail
    try { detail = JSON.parse(value).detail } catch { detail = null }
    if (Array.isArray(detail)) detail = detail.map(x => x.msg).join('；')
    const issue = new Error(typeof detail === 'string' ? detail : '请求未完成（HTTP ' + response.status + '）')
    issue.status = response.status
    throw issue
  }
  if (blob) {
    const url = URL.createObjectURL(value)
    blobs.add(url)
    return url
  }
  return value ? JSON.parse(value) : null
}

export const post = (path, body) => api(path, {method: 'POST', body})
export const aborted = error => error?.name === 'AbortError'
export const list = value => Array.isArray(value) ? value : (value?.items ?? [])
export const enc = encodeURIComponent

