import {
  auditPrescription,
  auditPrescriptionImage,
  fetchGraphAndStats,
  fetchReady,
  sendFeedback,
  streamChat,
} from './api.js';

let threadId = 'web-' + Math.random().toString(36).slice(2, 10);
let rawGraph = { nodes: [], edges: [] };
let activeLabelFilter = 'ALL';

const LABEL_COLOR = {
  Herb: '#1f5c45',
  Formula: '#2563eb',
  Pattern: '#7c3aed',
  SymptomTCM: '#d97706',
  DiseaseTCM: '#0d9488',
  DrugWM: '#db2777',
  Passage: '#475569',
  Effect: '#ea580c',
  toxic: '#b91c1c',
  default: '#64748b',
};

const chatArea = document.getElementById('chatArea');
const chatInput = document.getElementById('chatInput');
const sendBtn = document.getElementById('sendBtn');
const evidenceDrawer = document.getElementById('evidenceDrawer');

async function initStatus() {
  const el = document.getElementById('apiStatus');
  try {
    const { ok, data } = await fetchReady();
    const ver = data.dataset_version ? ` · v${data.dataset_version}` : '';
    const mode = data.agent_mode ? ` · ${data.agent_mode}` : '';
    el.textContent = (ok ? 'API：就绪' : 'API：降级') + ver + mode;
  } catch {
    el.textContent = 'API 未连接（请启动 tcm serve）';
  }
}

function renderAnswerText(container, text) {
  container.innerHTML = '';
  const idx = text.indexOf('⚠');
  if (idx >= 0) {
    container.append(document.createTextNode(text.slice(0, idx)));
    const warn = document.createElement('span');
    warn.className = 'warning';
    warn.textContent = text.slice(idx);
    container.append(warn);
  } else {
    container.textContent = text;
  }
}

function addMsg(role, text) {
  const div = document.createElement('div');
  div.className = 'msg ' + role;
  renderAnswerText(div, text);
  chatArea.appendChild(div);
  chatArea.scrollTop = chatArea.scrollHeight;
  return div;
}

function openEvidenceDrawer(ev, index) {
  evidenceDrawer.style.display = 'block';
  evidenceDrawer.innerHTML = '';
  const title = document.createElement('h4');
  title.textContent = `[E${index + 1}] ${ev.evidence_id}（类型：${ev.evidence_type}）`;
  const body = document.createElement('div');
  body.textContent = ev.text || '（无附加原文摘要）';
  const meta = document.createElement('div');
  meta.style.marginTop = '6px';
  meta.style.color = '#64748b';
  meta.textContent = `来源：${ev.source_title || ev.source_id || '图谱实体'}${ev.locator ? ' · ' + ev.locator : ''}`;
  evidenceDrawer.append(title, body, meta);
}

function attachMeta(div, { evidence, safety, requestId, traceId }) {
  const meta = document.createElement('div');
  meta.className = 'meta-bar';
  if (safety && safety.level) {
    const badge = document.createElement('span');
    badge.className = 'pill ' + safety.level;
    const rules = (safety.rules || []).join(', ');
    badge.textContent = `安全：${safety.level}${rules ? ' (' + rules + ')' : ''}`;
    meta.appendChild(badge);
  }
  if (Array.isArray(evidence)) {
    evidence.forEach((ev, idx) => {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'pill cite';
      chip.textContent = `[E${idx + 1}] ${ev.entity_name || ev.evidence_id}`;
      chip.onclick = () => openEvidenceDrawer(ev, idx);
      meta.appendChild(chip);
    });
  }
  if (meta.childNodes.length) div.appendChild(meta);

  if (requestId) {
    const fb = document.createElement('div');
    fb.className = 'feedback-row';
    for (const [rating, label] of [['helpful', '👍 准确有帮助'], ['not_helpful', '👎 需改进']]) {
      const btn = document.createElement('button');
      btn.textContent = label;
      btn.onclick = async () => {
        await sendFeedback({ requestId, traceId, rating });
        fb.textContent = '已写入质量反馈库与追踪链路。';
      };
      fb.appendChild(btn);
    }
    div.appendChild(fb);
  }
  chatArea.scrollTop = chatArea.scrollHeight;
}

async function send(question) {
  if (!question.trim()) return;
  addMsg('user', question);
  chatInput.value = '';
  sendBtn.disabled = true;
  const botDiv = addMsg('bot', '混合检索与安全校验中…');
  let streamedAnswer = '';
  let evidence = [];
  let safety = null;
  let requestId = null;
  let traceId = null;

  try {
    await streamChat(question, threadId, {
      evidence: (p) => { evidence = p; },
      safety: (p) => { safety = p; },
      token: (p) => {
        streamedAnswer += p.delta || '';
        renderAnswerText(botDiv, streamedAnswer);
      },
      answer: (p) => {
        streamedAnswer = p.answer || streamedAnswer;
        requestId = p.request_id || requestId;
        traceId = p.trace_id || traceId;
        if (p.safety) safety = p.safety;
        if (p.evidence) evidence = p.evidence;
        renderAnswerText(botDiv, streamedAnswer);
      },
    });
    attachMeta(botDiv, { evidence, safety, requestId, traceId });
  } catch (e) {
    botDiv.textContent = '请求失败：' + e.message;
  } finally {
    sendBtn.disabled = false;
    chatInput.focus();
  }
}

function renderAuditResult(box, data, ocrInfo = null) {
  box.style.display = 'block';
  box.className = 'audit-result ' + (data.safety?.level || 'safe');
  const lines = [];
  if (ocrInfo) {
    lines.push(`【照片 OCR 识别】中药：${(ocrInfo.herbs || []).join('、') || '无'}｜西药：${(ocrInfo.western_drugs || []).join('、') || '无'}（置信度 ${Math.round((ocrInfo.confidence || 0) * 100)}%）`);
  }
  lines.push(`[${(data.safety?.level || 'unknown').toUpperCase()}] ${data.summary}`);
  if (Array.isArray(data.drug_interactions) && data.drug_interactions.length) {
    lines.push('\n中西药相互作用明细：');
    for (const item of data.drug_interactions) {
      lines.push(`- ${item.herb} + ${item.drug_wm} [${item.severity}]：${item.mechanism} → ${item.clinical_action}`);
    }
  }
  box.textContent = lines.join('\n');
}

function bindAuditHandlers() {
  const box = document.getElementById('auditResult');
  const parseList = (val) => val.split(/[,，、\s]+/).map((s) => s.trim()).filter(Boolean);

  document.getElementById('auditBtn').onclick = async () => {
    const herbs = parseList(document.getElementById('auditHerbs').value);
    const westernDrugs = parseList(document.getElementById('auditDrugs').value);
    if (!herbs.length) return;
    box.style.display = 'block';
    box.className = 'audit-result';
    box.textContent = '执行五重确定性安全核验…';
    try {
      const data = await auditPrescription({
        herbs,
        westernDrugs,
        patientPregnant: document.getElementById('pregnantChk').checked,
      });
      renderAuditResult(box, data);
    } catch (e) {
      box.className = 'audit-result blocked';
      box.textContent = '核验失败：' + e.message;
    }
  };

  document.getElementById('photoInput').onchange = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    box.style.display = 'block';
    box.className = 'audit-result';
    box.textContent = `正在识别处方照片（${file.name}）并执行五重安全核验…`;
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        const extraWesternDrugs = parseList(document.getElementById('auditDrugs').value);
        const res = await auditPrescriptionImage({
          imageBase64: String(reader.result || ''),
          mimeType: file.type || 'image/jpeg',
          patientPregnant: document.getElementById('pregnantChk').checked,
          extraWesternDrugs,
        });
        renderAuditResult(box, res.audit, res.ocr);
      } catch (err) {
        box.className = 'audit-result blocked';
        box.textContent = '处方照片核验失败：' + err.message;
      } finally {
        e.target.value = '';
      }
    };
    reader.readAsDataURL(file);
  };
}

function renderGraph(nodes, edges) {
  const filteredNodes = activeLabelFilter === 'ALL'
    ? nodes
    : nodes.filter((n) => n.label === activeLabelFilter);
  const W = 900, H = 420;
  const nodesArr = filteredNodes.map((n, i) => ({
    ...n,
    x: W / 2 + Math.cos(i * 2.4) * (170 + (i % 5) * 26),
    y: H / 2 + Math.sin(i * 2.4) * (120 + (i % 4) * 22),
    vx: 0,
    vy: 0,
  }));
  const byName = new Map(nodesArr.map((n) => [n.name, n]));
  const links = edges
    .map((e) => ({ source: byName.get(e.source), target: byName.get(e.target), relation: e.relation }))
    .filter((l) => l.source && l.target);

  for (let iter = 0; iter < 120; iter++) {
    for (const n of nodesArr) {
      let fx = (W / 2 - n.x) * 0.0025;
      let fy = (H / 2 - n.y) * 0.0025;
      for (const m of nodesArr) {
        if (n === m) continue;
        const dx = n.x - m.x, dy = n.y - m.y;
        const d2 = dx * dx + dy * dy || 1;
        fx += (dx / d2) * 650;
        fy += (dy / d2) * 650;
      }
      for (const l of links) {
        const other = l.source === n ? l.target : l.target === n ? l.source : null;
        if (!other) continue;
        fx += (other.x - n.x) * 0.02;
        fy += (other.y - n.y) * 0.02;
      }
      n.vx = (n.vx + fx) * 0.5;
      n.vy = (n.vy + fy) * 0.5;
    }
    for (const n of nodesArr) {
      n.x = Math.max(36, Math.min(W - 36, n.x + n.vx));
      n.y = Math.max(26, Math.min(H - 26, n.y + n.vy));
    }
  }

  const colorOf = (n) =>
    n.toxicity === '有毒' || n.toxicity === '大毒' || n.safety_level === 'caution'
      ? '#b91c1c'
      : LABEL_COLOR[n.label] || LABEL_COLOR.default;

  let svg = `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:100%">`;
  for (const l of links) {
    svg += `<line x1="${l.source.x}" y1="${l.source.y}" x2="${l.target.x}" y2="${l.target.y}" stroke="#cbd5e1" stroke-width="1"/>`;
  }
  for (const n of nodesArr) {
    const r = n.label === 'Formula' ? 8 : 6;
    svg += `<circle class="node-circle" data-name="${n.name}" cx="${n.x}" cy="${n.y}" r="${r}" fill="${colorOf(n)}" opacity="0.92"><title>${n.label}: ${n.name}${n.toxicity ? '（' + n.toxicity + '）' : ''}</title></circle>`;
    if (n.label === 'Formula' || n.label === 'Pattern' || n.label === 'DrugWM' || colorOf(n) === '#b91c1c') {
      svg += `<text x="${n.x}" y="${n.y - 10}" text-anchor="middle" font-size="10" fill="#1e293b">${n.name}</text>`;
    }
  }
  svg += '</svg>';
  const host = document.getElementById('graph');
  host.innerHTML = svg;
  host.querySelectorAll('.node-circle').forEach((el) => {
    el.onclick = () => send(`查询「${el.dataset.name}」的详情`);
  });
}

async function initGraph() {
  try {
    const { graph, stats } = await fetchGraphAndStats(120);
    rawGraph = graph;
    if (stats) {
      const totalNodes = Object.values(stats.labels || {}).reduce((a, b) => a + b, 0);
      const totalRels = Object.values(stats.relations || {}).reduce((a, b) => a + b, 0);
      document.getElementById('graphStats').textContent = `节点 ${totalNodes} · 关系 ${totalRels}`;
    }
    renderGraph(rawGraph.nodes, rawGraph.edges);
  } catch {
    document.getElementById('graph').innerHTML =
      '<div style="padding:40px;text-align:center;color:#64748b">图谱不可达：请先启动存储与 API（tcm load → tcm serve）</div>';
  }
}

document.querySelectorAll('.filter-chip').forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll('.filter-chip').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    activeLabelFilter = btn.dataset.label || 'ALL';
    renderGraph(rawGraph.nodes, rawGraph.edges);
  };
});

document.getElementById('newSessionBtn').onclick = () => {
  threadId = 'web-' + Math.random().toString(36).slice(2, 10);
  chatArea.innerHTML = '<div class="msg bot">已开启新会话。支持临床辨证、配伍禁忌与中西药相互作用核验。</div>';
  evidenceDrawer.style.display = 'none';
};

sendBtn.onclick = () => send(chatInput.value);
chatInput.onkeydown = (e) => { if (e.key === 'Enter') send(chatInput.value); };
document.querySelectorAll('.quick button').forEach((btn) => {
  btn.onclick = () => send(btn.dataset.q);
});

initStatus();
initGraph();
bindAuditHandlers();
