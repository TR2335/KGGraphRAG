// 同源部署优先（nginx 反代或 FastAPI 静态托管）；仅 file:// 本地预览时回退 localhost:8000
export const API_BASE = window.location.protocol.startsWith('http')
  ? ''
  : 'http://127.0.0.1:8000';

export async function fetchReady() {
  const r = await fetch(`${API_BASE}/api/v1/ready`);
  return { ok: r.ok, data: await r.json() };
}

export async function fetchGraphAndStats(limit = 120) {
  const [gr, sr] = await Promise.all([
    fetch(`${API_BASE}/api/graph?limit=${limit}`),
    fetch(`${API_BASE}/api/v1/stats`),
  ]);
  if (!gr.ok) throw new Error('图谱服务不可达');
  return {
    graph: await gr.json(),
    stats: sr.ok ? await sr.json() : null,
  };
}

export async function auditPrescription({ herbs, westernDrugs, patientPregnant }) {
  const r = await fetch(`${API_BASE}/api/v1/audit/prescription`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      herbs,
      western_drugs: westernDrugs,
      patient_pregnant: patientPregnant,
    }),
  });
  const data = await r.json();
  if (!r.ok) throw new Error(data.message || data.detail || `HTTP ${r.status}`);
  return data;
}

export async function auditPrescriptionImage({ imageBase64, mimeType, patientPregnant, extraWesternDrugs }) {
  const r = await fetch(`${API_BASE}/api/v1/audit/prescription-image`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      image_base64: imageBase64,
      mime_type: mimeType,
      patient_pregnant: patientPregnant,
      extra_western_drugs: extraWesternDrugs,
    }),
  });
  const data = await r.json();
  if (!r.ok) throw new Error(data.message || data.detail || `HTTP ${r.status}`);
  return data;
}

export async function sendFeedback({ requestId, traceId, rating }) {
  await fetch(`${API_BASE}/api/v1/feedback`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ request_id: requestId, trace_id: traceId || null, rating }),
  });
}

export async function streamChat(question, threadId, handlers) {
  const url = `${API_BASE}/api/v1/chat/stream?q=${encodeURIComponent(question)}&thread_id=${encodeURIComponent(threadId)}`;
  const resp = await fetch(url);
  if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let eventName = 'message';

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() || '';
    for (const line of lines) {
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        const raw = line.slice(5).trim();
        if (!raw) continue;
        const payload = JSON.parse(raw);
        if (handlers[eventName]) handlers[eventName](payload);
      }
    }
  }
}
