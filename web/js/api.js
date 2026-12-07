// 接口调用：统一带上防跨站请求头，统一处理错误
export class ApiError extends Error {
  constructor(status, code, message) {
    super(message || '请求失败');
    this.status = status;
    this.code = code || '';
  }
}

let on401 = null;
export function setUnauthorizedHandler(fn) { on401 = fn; }

export function qs(o) {
  const p = new URLSearchParams();
  Object.keys(o || {}).forEach(k => {
    const v = o[k];
    if (v !== undefined && v !== null && v !== '') p.set(k, v);
  });
  const s = p.toString();
  return s ? '?' + s : '';
}

async function req(method, path, body) {
  let res;
  try {
    res = await fetch(path, {
      method, credentials: 'same-origin',
      headers: { 'X-Requested-With': 'fetch', 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (e) {
    throw new ApiError(0, 'network', '连不上服务。请检查网络，或确认服务还在运行。');
  }
  if (res.status === 204) return null;
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok) {
    const err = (data && data.error) || {};
    if (res.status === 401 && on401 && !/^\/api\/(auth|setup)\b/.test(path)) on401();
    throw new ApiError(res.status, err.code || 'http_' + res.status, err.message || '请求失败（' + res.status + '）');
  }
  return data;
}

// 给人看的错误文字：接口返回的用原话，程序自身出的错不外露细节
export function friendly(e) {
  return e && (e.status || e.code) ? e.message : '页面出了点问题，请刷新后重试。';
}

export const api = {
  get: p => req('GET', p),
  post: (p, b) => req('POST', p, b === undefined ? {} : b),
  put: (p, b) => req('PUT', b === undefined ? {} : b),
  del: p => req('DELETE', p, {}),
};
