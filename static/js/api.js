// Calls to the backend. Every function returns parsed JSON or throws ApiError.

export const UNREACHABLE = 'The server could not be reached.';

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export async function api(method, path, body) {
  const options = { method, headers: {} };
  if (body instanceof FormData) {
    options.body = body;
  } else if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch('/api' + path, options);
  } catch (error) {
    throw new ApiError(0, UNREACHABLE);
  }
  if (!response.ok) {
    let message = response.statusText;
    try {
      const data = await response.json();
      if (typeof data.detail === 'string') message = data.detail;
      else if (data.detail) message = JSON.stringify(data.detail);
    } catch (error) { /* the body was not JSON */ }
    throw new ApiError(response.status, message);
  }
  if (response.status === 204) return null;
  return response.json();
}

export const get = (path) => api('GET', path);
export const post = (path, body = {}) => api('POST', path, body);
export const put = (path, body = {}) => api('PUT', path, body);
export const patch = (path, body = {}) => api('PATCH', path, body);
export const del = (path) => api('DELETE', path);

// Builds a query string from an object and leaves out empty values.
export function query(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params || {})) {
    if (value !== undefined && value !== null && value !== '') search.set(key, value);
  }
  const text = search.toString();
  return text ? '?' + text : '';
}

// The address of a page image. variant is "original", "processed" or "thumb".
// params is an optional object of preprocessing values to preview. cacheKey
// is any value that changes when the image should be fetched again.
export function imageUrl(pageId, variant = 'processed', params = null, cacheKey = '') {
  return `/api/pages/${pageId}/image` + query({
    variant,
    params: params ? JSON.stringify(params) : '',
    v: cacheKey,
  });
}
