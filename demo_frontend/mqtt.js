const $ = (id) => document.getElementById(id);
const transitions = {
  opened: '异常事件开启',
  resolved: '事件已解除',
  observation_fault: '观测不可用',
  observation_restored: '观测已恢复',
  await_response: '等待回应',
  explicit_help: '已请求帮助',
  persistent_risk: '异常持续，继续处置',
  acknowledged_followup: '已确认，后续观察',
  escalate: '回应超时，升级提醒',
  observation_unavailable: '登记观测故障',
  command_timeout: '命令超时',
  device_unavailable: '设备不可用',
};
const tools = {
  turn_on_light: '开启照明',
  speak: '声音询问',
  start_alarm: '启动告警',
  record_incident: '记录事件',
  local_fallback: '本地备用处置',
  followup_note: '后续观察',
  notify_caregiver: '通知照护者',
  evacuation_prompt: '撤离提醒',
};
const postureNames = { horizontal: '水平姿态', upright: '直立姿态', unknown: '无法判断' };
let dataCache = null,
  filter = 'all',
  busy = false,
  waitingKey = '';
const text = (id, value) => {
  $(id).textContent = value;
};
function el(tag, content, className) {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  if (className) node.className = className;
  return node;
}
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  const use = document.createElementNS(svg.namespaceURI, 'use');
  use.setAttribute('href', `/icons.svg#${name}`);
  svg.append(use);
  return svg;
}
function empty(title, description, glyph = 'shield-check') {
  const box = el('div', undefined, 'empty');
  box.append(icon(glyph), el('strong', title), el('p', description));
  return box;
}
async function post(path, data) {
  const r = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  const result = await r.json();
  if (!r.ok) throw new Error(result.error || '请求失败');
  return result;
}
async function feedback(eventId, response) {
  if (busy) return;
  busy = true;
  try {
    const result = await post('/api/feedback', { event_id: eventId, response });
    text('feedback-result', result.message);
  } catch (e) {
    text('feedback-result', e.message);
  } finally {
    busy = false;
  }
}
function renderWaiting(data) {
  // Preserve actual button nodes during polling so focus/click is not lost.
  const key = JSON.stringify(data.waiting.map((e) => [e.event_id, e.deadline]));
  if (key !== waitingKey || !$('waiting').childNodes.length) {
    waitingKey = key;
    const box = $('waiting');
    box.replaceChildren();
    if (!data.waiting.length)
      box.append(
        empty(
          '暂无待确认事件',
          '需要你回应的事件会出现在这里。请保持观察输入持续运行。',
          'list-details',
        ),
      );
    for (const e of data.waiting) {
      const card = el('div', undefined, 'waiting-card');
      card.append(
        el('strong', `${e.room || '未配置房间'} · 疑似异常`),
        el('p', `事件 ${e.event_id}`),
      );
      const countdown = el('p');
      countdown.dataset.deadline = e.deadline;
      card.append(countdown);
      const actions = el('div', undefined, 'actions');
      for (const [label, value, style] of [
        ['我没事', 'safe', 'secondary'],
        ['需要帮助', 'help', 'help-button'],
      ]) {
        const button = el('button', label, style);
        button.onclick = () => feedback(e.event_id, value);
        actions.append(button);
      }
      card.append(actions);
      box.append(card);
    }
  }
  document.querySelectorAll('[data-deadline]').forEach((node) => {
    node.textContent = `剩余 ${Math.max(0, Math.ceil(Number(node.dataset.deadline) - Date.now() / 1000))} 秒`;
  });
}
function renderNodes(data) {
  const box = $('nodes');
  box.replaceChildren();
  const entries = Object.entries(data.nodes);
  let count = 0;
  if (!entries.length)
    box.append(empty('尚未发现节点', '启动执行端后，将自动显示可用能力。', 'server'));
  for (const [id, n] of entries) {
    const fresh =
      n.online && Number.isFinite(n.seen_at) && Math.abs(Date.now() / 1000 - n.seen_at) < 15;
    if (fresh) count++;
    const card = el('div', undefined, 'device');
    const title = el('div', undefined, 'device-title');
    title.append(icon('server'), el('strong', id), el('span', fresh ? '在线' : '离线／待更新'));
    card.append(
      title,
      el('small', n.virtual ? '虚拟执行端 · 不代表真实硬件' : '执行能力以实际回执为准'),
    );
    for (const capability of Array.isArray(n.tools) ? n.tools : [])
      card.append(el('span', tools[capability] || capability, 'tag'));
    box.append(card);
  }
  text('node-count', count);
}
function renderObservation(data) {
  const observations = data.events.filter((e) => e.topic === 'care/observations');
  const last = observations.at(-1);
  const obs = last?.data;
  const vision = obs?.vision || {};
  const age = obs ? Date.now() / 1000 - Number(obs.observed_at) : Infinity;
  const fresh = Number.isFinite(age) && age >= -2 && age <= 5;
  const replay = obs?.input_source === 'deterministic feature replay';
  const visual = obs?.input_source === 'local pose inference';
  text('source', obs ? (replay ? '特征回放' : visual ? '本地视觉' : '结构化输入') : '未接入');
  text('source-tag', obs ? (fresh ? '观测更新中' : '历史观测 · 已停止') : '等待输入');
  const lastEvent = data.events
    .filter((e) => e.topic === 'care/events' && e.data.transition)
    .at(-1);
  const state = !data.connected
    ? '通信断开'
    : !obs
      ? '等待观测'
      : !fresh
        ? '观测已停止'
        : data.waiting.length
          ? '等待回应'
          : lastEvent
            ? transitions[lastEvent.data.transition] || '接收观测中'
            : '接收观测中';
  text('current', state);
  text(
    'room',
    obs
      ? `${obs.room || '未配置房间'} · ${new Date(obs.observed_at * 1000).toLocaleTimeString('zh-CN', { hour12: false })}`
      : 'LOCAL OBSERVATION',
  );
  text(
    'scan-title',
    !obs
      ? '尚未接入观测'
      : !fresh
        ? '等待新的观测'
        : visual
          ? postureNames[vision.posture] || '姿态证据不足'
          : replay
            ? '正在体验特征回放'
            : '正在接收结构化观测',
  );
  text(
    'scan-description',
    !obs
      ? '连接本地摄像头或测试视频，分析人体姿态变化。也可先用特征回放体验自动处置。'
      : replay
        ? '当前数据由预设特征产生，用于验证自动联动；不是摄像头扫描结果。'
        : visual
          ? vision.diagnostic || '画面在采集端本地处理。此处只展示姿态证据，不作跌倒确诊。'
          : '仅显示接收到的结构化证据，请核对输入来源。',
  );
  text(
    'posture',
    visual
      ? vision.action?.label || postureNames[vision.posture] || '无法判断'
      : replay
        ? '回放特征'
        : '—',
  );
  text('people', visual && Number.isFinite(vision.person_count) ? vision.person_count : '—');
  text(
    'inference-time',
    visual && Number.isFinite(vision.inference_ms) ? `${vision.inference_ms.toFixed(1)} ms` : '—',
  );
  $('pose-icon').classList.toggle('horizontal', visual && fresh && vision.posture === 'horizontal');
  text(
    'observation-note',
    !fresh && obs
      ? '以上为最后一次观测，不代表当前人员状态。'
      : visual
        ? '水平姿态也可能是躺下或休息；当前规则仅用于课程实验。'
        : '未进行真实视觉推理时，不显示人数或推理耗时。',
  );
  $('replay').disabled = data.replay_status === 'running' || !data.connected;
  $('replay').replaceChildren(
    icon('player-play'),
    document.createTextNode(data.replay_status === 'running' ? '特征回放中…' : '体验特征回放'),
  );
  if (data.replay_error) text('feedback-result', `回放失败：${data.replay_error}`);
}
function renderTimeline(data) {
  const events = data.events;
  const latest = events.filter((e) => e.topic === 'care/events' && e.data.event_id).at(-1);
  const incident = latest?.data.event_id;
  const relevant = events.filter((e) => incident && e.data.event_id === incident);
  const lastPlan = relevant.filter((e) => e.topic === 'care/events').at(-1);
  const receipts = relevant.filter((e) => e.topic === 'care/receipts');
  const steps = [
    ['感知', incident ? '已生成事件证据' : '等待结构化观测', incident ? '已接收' : '等待'],
    [
      '知识策略',
      lastPlan
        ? transitions[lastPlan.data.transition] || lastPlan.data.transition
        : '按事件匹配本地处置策略',
      lastPlan ? '有事件记录' : '等待',
    ],
    [
      '执行',
      receipts.length
        ? `收到 ${receipts.length} 条回执，其中 ${receipts.filter((e) => e.data.status === 'ok').length} 条成功`
        : '尚未收到该事件执行回执',
      receipts.length ? '收到回执' : '等待',
    ],
    [
      '复核',
      data.waiting.length ? '等待用户回应，并持续观察' : '依据后续观测和回应更新状态',
      data.waiting.length
        ? '待回应'
        : lastPlan?.data.transition === 'observation_fault'
          ? '输入故障'
          : lastPlan?.data.transition === 'resolved'
            ? '已解除'
            : '持续观察',
    ],
  ];
  $('timeline').replaceChildren();
  steps.forEach((s, i) => {
    const li = el('li');
    const desc = el('div', undefined, 'step-text');
    desc.append(el('strong', s[0]), el('small', s[1]));
    li.append(
      el('span', String(i + 1).padStart(2, '0'), 'step-index'),
      desc,
      el('span', s[2], 'step-state'),
    );
    $('timeline').append(li);
  });
}
function renderEvents(data) {
  let rows = data.events.filter(
    (e) => e.topic === 'care/events' || e.topic === 'care/receipts' || e.topic === 'care/history',
  );
  if (filter !== 'all') rows = rows.filter((e) => e.topic === `care/${filter}`);
  rows = rows.slice(-30).reverse();
  const body = $('event-rows');
  body.replaceChildren();
  if (!rows.length) {
    const cell = el('td', '暂无记录。事件发生后将显示实际证据。');
    cell.colSpan = 4;
    const row = el('tr');
    row.append(cell);
    body.append(row);
  }
  for (const e of rows) {
    const d = e.data;
    const row = el('tr');
    const history = e.topic === 'care/history';
    const label = history
      ? '历史观测隔离'
      : tools[d.tool] || transitions[d.transition] || d.transition || '事件';
    const status = history
      ? '不触发动作'
      : d.status === 'ok'
        ? d.virtual_device
          ? '虚拟执行成功'
          : '设备执行回执'
        : d.status || transitions[d.transition] || '已记录';
    const id = el('td', d.event_id || d.observation_id || '—', 'event-id');
    id.title = id.textContent;
    row.append(
      el('td', new Date(e.received_at * 1000).toLocaleTimeString('zh-CN', { hour12: false })),
      el('td', label),
      id,
      el('td', status),
    );
    body.append(row);
  }
}
function render(data) {
  dataCache = data;
  const plan = data.events.filter((e) => e.topic === 'care/plans').at(-1);
  text(
    'decision',
    plan ? JSON.stringify(plan.data, null, 2) : '等待实际动作计划；不会补造决策记录。',
  );
  text('status', data.connected ? 'Broker 已连接' : 'Broker 未连接');
  $('status').classList.toggle('offline', !data.connected);
  text('pending-count', data.waiting.length);
  renderWaiting(data);
  renderNodes(data);
  renderObservation(data);
  renderTimeline(data);
  renderEvents(data);
  text('raw', JSON.stringify(data.events, null, 2));
  text(
    'camera-command',
    `uv run python mqtt_vision.py --camera 0 --pose-model /绝对路径/pose.pt --room bedroom --port ${data.mqtt_port || 1883}`,
  );
}
async function refresh() {
  try {
    const r = await fetch('/api/status');
    if (!r.ok) throw new Error('status');
    render(await r.json());
  } catch (e) {
    text('status', '面板服务连接失败');
    $('status').classList.add('offline');
    $('replay').disabled = true;
  } finally {
    setTimeout(refresh, 1000);
  }
}
$('replay').onclick = async () => {
  try {
    $('replay').disabled = true;
    const result = await post('/api/replay', { mode: 'feature_replay' });
    text('feedback-result', result.message);
  } catch (e) {
    text('feedback-result', e.message);
  }
};
for (const id of ['connect', 'camera-help']) $(id).onclick = () => $('camera-dialog').showModal();
$('close-dialog').onclick = () => $('camera-dialog').close();
document.querySelectorAll('[data-filter]').forEach((button) => {
  button.onclick = () => {
    filter = button.dataset.filter;
    document.querySelectorAll('[data-filter]').forEach((item) => {
      item.classList.toggle('selected', item === button);
    });
    if (dataCache) renderEvents(dataCache);
  };
});
document.querySelectorAll('nav a').forEach((link) => {
  link.onclick = () => {
    document.querySelectorAll('nav a').forEach((item) => {
      item.classList.toggle('active', item === link);
    });
  };
});
refresh();

let cameraStream = null,
  cameraVideoUrl = null,
  cameraGeneration = 0,
  cameraTimer = null,
  cameraAbort = null;
const cameraRenderer = new window.CareCameraPreview.CameraPreview(
  $('camera-video'),
  $('camera-skeleton'),
  $('camera-preview'),
  drawSkeleton,
);
async function refreshCameraChoices(generation, stream) {
  if (!navigator.mediaDevices?.enumerateDevices) return;
  const devices = (await navigator.mediaDevices.enumerateDevices()).filter(
    (d) => d.kind === 'videoinput',
  );
  if (generation !== cameraGeneration) return;
  const selected = stream.getVideoTracks()[0]?.getSettings().deviceId || $('camera-device').value;
  $('camera-device').replaceChildren(
    new Option('浏览器默认', ''),
    ...devices.map(
      (device, index) => new Option(device.label || `摄像头 ${index + 1}`, device.deviceId),
    ),
  );
  if (devices.some((d) => d.deviceId === selected)) $('camera-device').value = selected;
}
$('camera-device').onchange = () => {
  if (cameraStream) $('camera-start').onclick();
};
$('camera-overlay').onchange = () => {
  cameraRenderer.showSkeleton = $('camera-overlay').checked;
};
$('camera-compatible').onchange = () => {
  cameraRenderer.compatible = $('camera-compatible').checked;
};
async function stopCamera(keepCanvas = false) {
  cameraGeneration++;
  clearTimeout(cameraTimer);
  cameraTimer = null;
  cameraAbort?.abort();
  cameraAbort = null;
  cameraRenderer.stop(keepCanvas);
  if (cameraStream)
    cameraStream.getTracks().forEach((track) => {
      track.stop();
    });
  cameraStream = null;
  if (cameraVideoUrl) URL.revokeObjectURL(cameraVideoUrl);
  cameraVideoUrl = null;
  const video = $('camera-video');
  video.pause();
  video.srcObject = null;
  video.removeAttribute('src');
  video.load();
  video.hidden = true;
  $('camera-stop').hidden = true;
  $('camera-start').hidden = false;
  $('video-start').hidden = false;
  text('feedback-result', '视频/摄像头输入已停止，后端将按断流处理。');
}
async function runVisionFrames(generation, startNote, shouldStop) {
  if (generation !== cameraGeneration) return;
  cameraRenderer.start();
  const abort = new AbortController();
  cameraAbort = abort;
  const video = $('camera-video');
  $('camera-start').hidden = true;
  $('video-start').hidden = true;
  $('camera-stop').hidden = false;
  const canvas = document.createElement('canvas');
  const context = canvas.getContext('2d', { alpha: false, willReadFrequently: true });
  let firstFrame = true;
  text('feedback-result', startNote);
  async function frame() {
    if (generation !== cameraGeneration) return;
    if (shouldStop && shouldStop(video)) {
      await stopCamera(true);
      text('feedback-result', '测试视频播放完成，请在右侧查看事件与处置流程。');
      return;
    }
    try {
      if (video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
        cameraTimer = setTimeout(frame, 100);
        return;
      }
      const width = Math.min(640, video.videoWidth);
      const height = Math.max(1, Math.round((width * video.videoHeight) / video.videoWidth));
      if (canvas.width !== width) canvas.width = width;
      if (canvas.height !== height) canvas.height = height;
      const capturedAt = performance.now();
      context.drawImage(video, 0, 0, width, height);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.75));
      if (generation !== cameraGeneration) return;
      if (!blob) throw new Error('无法读取视频帧，请尝试兼容预览或其他浏览器');
      const url = firstFrame ? '/api/camera-frame?reset=1' : '/api/camera-frame';
      const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'image/jpeg' },
        body: blob,
        signal: abort.signal,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || '推理失败');
      if (generation === cameraGeneration) {
        firstFrame = false;
        cameraRenderer.update(result.vision, capturedAt);
        // Target ten samples/second including inference time, with one request in flight.
        cameraTimer = setTimeout(frame, Math.max(0, 100 - (performance.now() - capturedAt)));
      }
    } catch (e) {
      if (generation !== cameraGeneration || e.name === 'AbortError') return;
      await stopCamera();
      text('feedback-result', '视觉推理停止：' + e.message);
    }
  }
  frame();
}
$('camera-stop').onclick = () => stopCamera();
$('camera-start').onclick = async () => {
  await stopCamera();
  const generation = ++cameraGeneration;
  try {
    if (!dataCache?.connected) throw new Error('请先连接 Broker');
    const selectedDevice = $('camera-device').value;
    const stream = await navigator.mediaDevices.getUserMedia({
      video: {
        width: { ideal: 640 },
        height: { ideal: 480 },
        frameRate: { ideal: 15, max: 30 },
        ...(selectedDevice ? { deviceId: { exact: selectedDevice } } : {}),
      },
      audio: false,
    });
    if (generation !== cameraGeneration) {
      stream.getTracks().forEach((track) => {
        track.stop();
      });
      return;
    }
    cameraStream = stream;
    refreshCameraChoices(generation, stream).catch(() => {});
    for (const track of stream.getVideoTracks()) {
      track.onended = () => {
        if (generation === cameraGeneration) {
          stopCamera();
          text('feedback-result', '摄像头已断开，请重新选择设备并开启。');
        }
      };
    }
    const video = $('camera-video');
    video.srcObject = stream;
    video.hidden = false;
    await video.play();
    runVisionFrames(
      generation,
      '本机摄像头已开启，首次加载模型可能需要几秒。请让肩部和髋部进入画面。',
    );
  } catch (e) {
    if (generation !== cameraGeneration) return;
    await stopCamera();
    text('feedback-result', '无法开启摄像头：' + e.message);
  }
};
$('video-file').onchange = async (event) => {
  const file = event.target.files?.[0];
  event.target.value = '';
  if (!file) return;
  await stopCamera();
  const generation = ++cameraGeneration;
  try {
    if (!dataCache?.connected) throw new Error('请先连接 Broker');
    if (cameraVideoUrl) URL.revokeObjectURL(cameraVideoUrl);
    cameraVideoUrl = URL.createObjectURL(file);
    const video = $('camera-video');
    video.srcObject = null;
    video.muted = true;
    video.playsInline = true;
    video.loop = false;
    video.autoplay = false;
    video.src = cameraVideoUrl;
    video.hidden = false;
    if (video.readyState < 2) {
      await new Promise((resolve, reject) => {
        video.onloadeddata = () => resolve();
        video.onerror = () => reject(new Error('浏览器不支持该视频编码，请使用 H.264 MP4'));
      });
    }
    video.pause();
    const preparation = new AbortController();
    cameraAbort = preparation;
    $('camera-stop').hidden = false;
    $('camera-start').hidden = true;
    $('video-start').hidden = true;
    text('feedback-result', '正在准备本机姿态模型，视频将在就绪后从头播放…');
    const response = await fetch('/api/camera-prepare', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: '{}',
      signal: preparation.signal,
    });
    const ready = await response.json();
    if (!response.ok || !ready.ready) throw new Error(ready.error || '本机姿态模型未就绪');
    if (generation !== cameraGeneration) return;
    video.currentTime = 0;
    await video.play();
    runVisionFrames(
      generation,
      `已导入测试视频「${file.name}」，正在进行采样姿态推理与联动…`,
      (el) => el.ended,
    );
  } catch (e) {
    if (generation !== cameraGeneration) return;
    await stopCamera();
    text('feedback-result', '无法导入视频：' + e.message);
  }
};

let voiceRecognition = null,
  voiceListening = false,
  lastVoiceTriggerAt = 0;
function stopVoiceListen(note) {
  voiceListening = false;
  if (voiceRecognition) {
    try {
      voiceRecognition.onend = null;
      voiceRecognition.stop();
    } catch {}
  }
  voiceRecognition = null;
  $('voice-listen').className = 'secondary';
  $('voice-listen').innerHTML = '<svg><use href="/icons.svg#microphone"/></svg>语音求助监听';
  if (note) text('feedback-result', note);
}
$('voice-listen').onclick = () => {
  if (voiceListening) return stopVoiceListen('已停止语音求助监听。');
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    return text('feedback-result', '当前浏览器不支持实时语音识别，请使用 Safari 或 Chrome。');
  }
  if (!dataCache?.connected) return text('feedback-result', '请先连接 Broker 再开启监听。');
  const rec = new SpeechRec();
  rec.lang = 'zh-CN';
  rec.continuous = true;
  rec.interimResults = true;
  voiceRecognition = rec;
  voiceListening = true;
  $('voice-listen').className = 'primary';
  $('voice-listen').innerHTML = '<svg><use href="/icons.svg#microphone"/></svg>监听中…';
  text(
    'feedback-result',
    '已开启实时语音求助监听（说“救命 / 摔倒了 / 帮帮我 / 需要帮助”即可触发）。',
  );
  rec.onresult = async (event) => {
    const transcript = window.CareVoiceHelp.finalTranscript(event);
    if (!transcript) return;
    text('feedback-result', `语音监听中（识别到：“${transcript}”）`);
    if (window.CareVoiceHelp.isExplicitHelp(transcript) && Date.now() - lastVoiceTriggerAt > 5000) {
      lastVoiceTriggerAt = Date.now();
      try {
        const res = await fetch('/api/voice-help', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ transcript }),
        });
        const body = await res.json();
        text('feedback-result', res.ok ? `捕获求助“${transcript}”：${body.message}` : body.error);
      } catch (e) {
        text('feedback-result', '语音求助上报失败：' + e.message);
      }
    }
  };
  rec.onerror = (event) => {
    if (event.error === 'not-allowed' || event.error === 'service-not-allowed') {
      stopVoiceListen('麦克风或语音识别权限被拒绝，请在浏览器设置中允许。');
    }
  };
  rec.onend = () => {
    if (voiceListening) {
      try {
        rec.start();
      } catch {}
    }
  };
  try {
    rec.start();
  } catch (e) {
    stopVoiceListen('无法启动语音监听：' + e.message);
  }
};
window.addEventListener('pagehide', () => {
  if (cameraStream)
    cameraStream.getTracks().forEach((track) => {
      track.stop();
    });
});

function drawSkeleton(vision) {
  const target = $('camera-skeleton'),
    ctx = target.getContext('2d');
  const links = [
    [0, 1],
    [0, 2],
    [1, 3],
    [2, 4],
    [5, 6],
    [5, 7],
    [7, 9],
    [6, 8],
    [8, 10],
    [5, 11],
    [6, 12],
    [11, 12],
    [11, 13],
    [13, 15],
    [12, 14],
    [14, 16],
  ];
  const colors = ['#65f5cf', '#c5a3ff', '#ffd178', '#79caff'];
  (vision.keypoints || []).forEach((points, index) => {
    const valid = (p) =>
      Array.isArray(p) &&
      p.length === 3 &&
      p.every(Number.isFinite) &&
      p[2] >= 0.5 &&
      p[0] >= 0 &&
      p[0] <= 1 &&
      p[1] >= 0 &&
      p[1] <= 1;
    ctx.strokeStyle = colors[index % colors.length];
    ctx.fillStyle = ctx.strokeStyle;
    ctx.lineWidth = 3;
    ctx.lineCap = 'round';
    for (const [a, b] of links) {
      if (valid(points[a]) && valid(points[b])) {
        ctx.beginPath();
        ctx.moveTo(points[a][0] * target.width, points[a][1] * target.height);
        ctx.lineTo(points[b][0] * target.width, points[b][1] * target.height);
        ctx.stroke();
      }
    }
    for (const p of points) {
      if (valid(p)) {
        ctx.beginPath();
        ctx.arc(p[0] * target.width, p[1] * target.height, 4, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    const visiblePts = points.filter(valid);
    if (visiblePts.length >= 2) {
      const xs = visiblePts.map((p) => p[0] * target.width);
      const ys = visiblePts.map((p) => p[1] * target.height);
      const x1 = Math.max(4, Math.min(...xs) - 18);
      const y1 = Math.max(4, Math.min(...ys) - 24);
      const x2 = Math.min(target.width - 4, Math.max(...xs) + 18);
      const y2 = Math.min(target.height - 4, Math.max(...ys) + 18);
      ctx.lineWidth = 2;
      ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
      ctx.fillText(`person #${index + 1}`, x1 + 4, Math.max(16, y1 - 6));
    }
  });
  ctx.fillStyle = '#16233bd9';
  ctx.fillRect(10, 10, Math.min(target.width - 20, 580), 30);
  ctx.fillStyle = 'white';
  ctx.font = '13px sans-serif';
  ctx.fillText(
    `${vision.action?.label || '动作证据不足'} · ${vision.person_count} 人 · ${vision.inference_ms} ms`,
    20,
    30,
  );
}

async function loadReviews() {
  try {
    const response = await fetch('/api/workflows/care-incident-review/runs');
    if (!response.ok) throw new Error();
    const { runs } = await response.json();
    const reviews = runs.filter((run) => run.workflowId === 'care-incident-review');
    text(
      'reviews',
      reviews
        .slice(0, 8)
        .map((run) => {
          const result = run.steps[0]?.result;
          const detail =
            result?.code === 'MODEL_AUTH_FAILED'
              ? '模型服务拒绝密钥'
              : result?.review || result?.code || run.status;
          return run.id + '  ' + detail;
        })
        .join('\n') || '尚未收到触发复核的风险事件。',
    );
  } catch {
    text('reviews', '无法读取复核记录，请确认当前打开的是统一网关。');
  }
}
$('load-reviews').onclick = loadReviews;
loadReviews();
setInterval(loadReviews, 5000);

window.addEventListener('pagehide', () => {
  stopCamera();
});
