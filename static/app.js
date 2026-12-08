const chat = document.getElementById('chat'), input = document.getElementById('input');
let convId = null, busy = false;

// ---- tiny, safe Markdown renderer (escapes HTML first) ----
function esc(s) { return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
function inline(s) {
  s = esc(s).replace(/&lt;br\s*\/?&gt;/gi, '<br>');
  s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\*)/g, '$1<em>$2</em>');
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  return s;
}
function renderMd(text) {
  return text.split('```').map((part, idx) => {
    if (idx % 2) return '<pre><code>' + esc(part.replace(/^[^\n]*\n/, '')) + '</code></pre>';
    const lines = part.split('\n'); let out = '', list = null;
    const close = () => { if (list) { out += '</' + list + '>'; list = null; } };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i], t = line.trim();
      if (!t) { close(); continue; }
      let m;
      if ((m = t.match(/^(#{1,4})\s+(.*)/))) { close(); out += '<h' + (m[1].length + 2) + '>' + inline(m[2]) + '</h' + (m[1].length + 2) + '>'; continue; }
      if (/^(-{3,}|\*{3,})$/.test(t)) { close(); out += '<hr>'; continue; }
      if (t.startsWith('|') && i + 1 < lines.length && /^\|?\s*:?-{2,}/.test(lines[i + 1].trim())) {
        close();
        const cells = r => r.trim().replace(/^\||\|$/g, '').split('|').map(c => inline(c.trim()));
        out += '<div class="tw"><table><thead><tr>' + cells(t).map(c => '<th>' + c + '</th>').join('') + '</tr></thead><tbody>';
        i += 2;
        while (i < lines.length && lines[i].trim().startsWith('|')) { out += '<tr>' + cells(lines[i]).map(c => '<td>' + c + '</td>').join('') + '</tr>'; i++; }
        i--; out += '</tbody></table></div>'; continue;
      }
      if ((m = t.match(/^[-*•]\s+(.*)/))) { if (list !== 'ul') { close(); out += '<ul>'; list = 'ul'; } out += '<li>' + inline(m[1]) + '</li>'; continue; }
      if ((m = t.match(/^\d+[.)]\s+(.*)/))) { if (list !== 'ol') { close(); out += '<ol>'; list = 'ol'; } out += '<li>' + inline(m[1]) + '</li>'; continue; }
      close(); out += '<p>' + inline(t) + '</p>';
    }
    close(); return out;
  }).join('');
}

function addMsg(text, cls) {
  const d = document.createElement('div');
  d.className = 'msg ' + cls;
  if (cls === 'bot') d.innerHTML = renderMd(text); else d.textContent = text;
  chat.appendChild(d); chat.scrollTop = chat.scrollHeight; return d;
}
function welcome() {
  chat.innerHTML = '';
  addMsg("Hi! I'm CampusBot 🎓 Ask me about admissions, courses, exams, fees, hostel, library or placements. You can also use the 🎤 button or pick a reply language.", 'bot');
}

async function send(text) {
  if (busy) return; busy = true;
  addMsg(text, 'user');
  const bubble = addMsg('', 'bot streaming'); bubble.textContent = 'Thinking...'; bubble.classList.add('typing');
  let buf = '', failed = false;
  try {
    const r = await fetch('/api/chat', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: text, conversation_id: convId, language: document.getElementById('lang').value})});
    if (!r.ok) { const e = await r.json().catch(() => ({})); throw new Error(e.error || 'Request failed'); }
    const reader = r.body.getReader(), dec = new TextDecoder(); let pending = '';
    while (true) {
      const {value, done} = await reader.read(); if (done) break;
      pending += dec.decode(value, {stream: true});
      const events = pending.split('\n\n'); pending = events.pop();
      for (const ev of events) {
        if (!ev.startsWith('data: ')) continue;
        const o = JSON.parse(ev.slice(6));
        if (o.conversation_id) convId = o.conversation_id;
        if (o.delta) { buf += o.delta; bubble.classList.remove('typing'); bubble.innerHTML = renderMd(buf); chat.scrollTop = chat.scrollHeight; }
        if (o.error) { failed = true; bubble.className = 'msg err'; bubble.textContent = o.error; }
      }
    }
  } catch (e) { failed = true; bubble.className = 'msg err'; bubble.textContent = e.message || 'Network error. Is the server running?'; }
  bubble.classList.remove('streaming');
  busy = false; if (!failed) loadHistory();
}

document.getElementById('form').addEventListener('submit', e => {
  e.preventDefault();
  const t = input.value.trim(); if (!t) return;
  input.value = ''; send(t);
});

// ---- history ----
async function loadHistory() {
  const items = await (await fetch('/api/history')).json();
  const ul = document.getElementById('historyList'); ul.innerHTML = '';
  items.forEach(it => {
    const li = document.createElement('li'); li.textContent = it.title;
    if (it.id === convId) li.className = 'active';
    li.onclick = async () => {
      convId = it.id; chat.innerHTML = '';
      (await (await fetch('/api/history/' + it.id)).json()).forEach(m => addMsg(m.content, m.role === 'user' ? 'user' : 'bot'));
      loadHistory();
    };
    ul.appendChild(li);
  });
}
document.getElementById('newBtn').onclick = () => { convId = null; welcome(); loadHistory(); };

// ---- clear & download ----
document.getElementById('clearBtn').onclick = async () => {
  if (convId && confirm('Clear this conversation?')) await fetch('/api/history/' + convId, {method: 'DELETE'});
  convId = null; welcome(); loadHistory();
};
document.getElementById('downloadBtn').onclick = () => {
  if (!convId) return alert('Nothing to download yet.');
  window.location = '/api/download/' + convId;
};

// ---- voice input (Web Speech API; works in Chrome/Edge) ----
const mic = document.getElementById('micBtn');
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
if (!SR) { mic.disabled = true; mic.title = 'Voice input not supported in this browser'; }
else {
  const rec = new SR();
  const codes = {English:'en-IN', Hindi:'hi-IN', Telugu:'te-IN', Tamil:'ta-IN', Kannada:'kn-IN', Spanish:'es-ES', French:'fr-FR'};
  rec.onresult = e => { input.value = e.results[0][0].transcript; };
  rec.onend = () => mic.classList.remove('rec');
  mic.onclick = () => {
    rec.lang = codes[document.getElementById('lang').value] || 'en-IN';
    mic.classList.add('rec'); rec.start();
  };
}
welcome(); loadHistory();
