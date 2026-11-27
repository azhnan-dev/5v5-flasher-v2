const API_BASE = import.meta.env.VITE_API_BASE || 'http://127.0.0.1:8765';

async function req(path, opts = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    const msg = (data && (data.detail || data.message)) || res.statusText || 'Request failed';
    throw new Error(msg);
  }
  return data;
}

export const api = {
  base: API_BASE,
  health: () => req('/health'),
  network: () => req('/network/interfaces'),
  defaults: () => req('/config/defaults'),
  actions: () => req('/actions'),
  createJob: (action, params = {}, type) => req('/jobs', { method: 'POST', body: JSON.stringify({ action, params, type }) }),
  getJob: (id) => req(`/jobs/${id}`),
  stopJob: (id) => req(`/jobs/${id}/stop`, { method: 'POST' }),
  history: (qs = '') => req(`/history${qs}`),
  historyJobs: () => req('/history/jobs'),
  streamUrl: (id) => `${API_BASE}/jobs/${id}/stream`,
};
