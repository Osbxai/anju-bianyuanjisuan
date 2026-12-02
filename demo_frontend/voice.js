(() => {
  const start = document.getElementById('voice-start');
  const stop = document.getElementById('voice-stop');
  const state = document.getElementById('voice-state');
  const transcript = document.getElementById('voice-transcript');
  document.getElementById('voice-read').onclick = () => {
    const text = document.getElementById('answer').textContent;
    if (!text.trim()) {
      state.textContent = '暂无可朗读的回复。';
      return;
    }
    if (!window.speechSynthesis) {
      state.textContent = '当前浏览器没有提供语音朗读。';
      return;
    }
    speechSynthesis.cancel();
    const speech = new SpeechSynthesisUtterance(text);
    speech.lang = 'zh-CN';
    speechSynthesis.speak(speech);
  };

  let socket = null;
  let running = false;
  const interrupt = document.getElementById('voice-interrupt');
  function finish() {
    running = false;
    interrupt.disabled = true;
    document.getElementById('chat').disabled = false;
  }
  window.sendVoiceTask = async (task) => {
    const response = await fetch('/api/voice/state');
    if (!response.ok) return false;
    const config = await response.json();
    if (!config.port) return false;
    if (location.protocol === 'https:' && !config.secure)
      throw Error('HTTPS 控制台需要加密语音连接，请在服务端配置语音 TLS。');
    if (running) throw Error('已有语音任务执行中');
    const answer = document.getElementById('answer');
    answer.textContent = '正在连接语音通道…';
    await new Promise((resolve, reject) => {
      socket = new WebSocket(
        (config.secure ? 'wss://' : 'ws://') + location.hostname + ':' + config.port + '/voice',
      );
      socket.onopen = () => {
        running = true;
        interrupt.disabled = false;
        document.getElementById('chat').disabled = true;
        answer.textContent = '';
        socket.send(
          JSON.stringify({
            type: 'transcript',
            productId: task.productId,
            deviceId: task.deviceId,
            text: task.message,
          }),
        );
        resolve();
      };
      socket.onerror = () => {
        finish();
        reject(Error('语音通道连接失败'));
      };
      socket.onclose = () => {
        if (running) state.textContent = '连接已断开，请检查任务执行记录。';
        finish();
      };
      socket.onmessage = (event) => {
        const data = JSON.parse(event.data);
        if (data.type === 'complete') {
          answer.textContent = data.content;
          state.textContent = '任务已完成，可以朗读回复。';
          finish();
          socket.close();
        } else if (data.type === 'error') {
          state.textContent =
            data.code === 'SESSION_INTERRUPTED' ? '任务已中断。' : '任务失败：' + data.code;
          finish();
          socket.close();
        } else {
          state.textContent = data.type === 'tool_start' ? '正在执行设备工具…' : '正在处理任务…';
        }
      };
    });
    return true;
  };
  interrupt.onclick = () => {
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: 'interrupt' }));
      interrupt.disabled = true;
      state.textContent = '已请求中断，正在等待当前模型请求结束。';
    }
  };
  window.addEventListener('pagehide', () => socket?.close());
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) {
    start.disabled = true;
    state.textContent = '当前浏览器没有提供语音识别，请在 Chrome 或 Edge 中使用。';
    return;
  }
  const recognition = new Recognition();
  recognition.lang = 'zh-CN';
  recognition.interimResults = true;
  recognition.continuous = false;
  let active = false;
  recognition.onstart = () => {
    active = true;
    start.disabled = true;
    stop.disabled = false;
    state.textContent = '正在听取，请说出设备任务。';
  };
  recognition.onresult = (event) => {
    let text = '';
    for (const result of event.results) text += result[0].transcript;
    transcript.textContent = text;
    if (event.results[event.results.length - 1].isFinal) {
      document.getElementById('message').value = text;
      state.textContent = '已转成文字，请检查后发送任务。';
    }
  };
  recognition.onerror = (event) => {
    state.textContent =
      event.error === 'not-allowed' ? '请允许浏览器使用麦克风。' : '识别未完成，请重试。';
  };
  recognition.onend = () => {
    active = false;
    start.disabled = false;
    stop.disabled = true;
  };
  start.onclick = () => {
    if (!active) recognition.start();
  };
  stop.onclick = () => recognition.stop();
  window.addEventListener('pagehide', () => {
    recognition.abort();
    speechSynthesis.cancel();
  });
})();

/* Local microphone PCM mode. Audio is sent only after an explicit button press. */
(() => {
  const start = document.getElementById('pcm-start'),
    stop = document.getElementById('pcm-stop'),
    cancel = document.getElementById('pcm-cancel');
  const status = document.getElementById('pcm-state');
  if (!start) return;
  let socket,
    context,
    media,
    processor,
    timer,
    recording = false,
    tail = [];
  let playback = [];
  function release() {
    clearTimeout(timer);
    recording = false;
    if (processor) {
      processor.disconnect();
      processor.onaudioprocess = null;
      processor = null;
    }
    media?.getTracks().forEach((track) => {
      track.stop();
    });
    media = null;
    stop.disabled = true;
  }
  async function close() {
    release();
    const closingSocket = socket;
    socket = null;
    closingSocket?.close();
    const closingContext = context;
    context = null;
    if (closingContext && closingContext.state !== 'closed')
      await closingContext.close().catch(() => {});
    tail = [];
    playback = [];
    start.disabled = false;
    cancel.disabled = true;
  }
  stop.onclick = () => {
    if (!recording) return;
    release();
    if (tail.length) {
      while (tail.length < 960) tail.push(0);
      socket.send(window.CareAudioCodec.encode(tail));
      tail = [];
    }
    socket.send(JSON.stringify({ type: 'audio_end' }));
    status.textContent = '正在本机识别并处理任务…';
  };
  cancel.onclick = () => {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'interrupt' }));
    close();
    status.textContent = '已取消语音任务。';
  };
  start.onclick = async () => {
    start.disabled = true;
    try {
      const state = await (await fetch('/api/voice/state')).json();
      if (!state.pcmEnabled || !state.port) {
        const reason = {
          SPEECH_MODEL_MISSING: '本机识别模型尚未缓存，请准备模型后重启；也可使用浏览器语音输入。',
          LOCAL_SPEECH_UNAVAILABLE: '当前运行环境未提供本机语音依赖，可使用浏览器语音输入。',
        }[state.pcmIssue];
        throw Error(reason || '请先在设置中启用本机语音，再重启网关并指定语音端口。');
      }
      start.disabled = true;
      cancel.disabled = false;
      tail = [];
      playback = [];
      context = new AudioContext({ sampleRate: 16000 });
      await context.resume();
      socket = new WebSocket(
        (state.secure ? 'wss://' : 'ws://') + location.hostname + ':' + state.port + '/voice',
      );
      socket.binaryType = 'arraybuffer';
      const activeSocket = socket;
      socket.onerror = () => {
        if (socket !== activeSocket) return;
        status.textContent = '语音连接失败。';
        close();
      };
      socket.onclose = () => {
        if (socket !== activeSocket) return;
        close();
      };
      socket.onopen = () =>
        socket.send(
          JSON.stringify({
            type: 'audio_start',
            productId: document.getElementById('product').value,
            deviceId: document.getElementById('device').value,
            sampleRate: 16000,
            channels: 1,
            encoding: 'pcm_s16le',
          }),
        );
      socket.onmessage = async (event) => {
        if (socket !== activeSocket) return;
        try {
          if (event.data instanceof ArrayBuffer) {
            playback.push(window.CareAudioCodec.decode(event.data));
            return;
          }
          const data = JSON.parse(event.data);
          if (data.type === 'audio_ready') {
            const captured = await navigator.mediaDevices.getUserMedia({
              audio: { channelCount: 1, echoCancellation: true },
            });
            if (socket !== activeSocket || activeSocket.readyState !== WebSocket.OPEN) {
              captured.getTracks().forEach((track) => {
                track.stop();
              });
              return;
            }
            media = captured;
            const source = context.createMediaStreamSource(media);
            processor = context.createScriptProcessor(2048, 1, 1);
            processor.onaudioprocess = (event) => {
              if (!recording || socket.readyState !== WebSocket.OPEN) return;
              const samples = event.inputBuffer.getChannelData(0),
                ratio = context.sampleRate / 16000;
              for (let i = 0; i < samples.length; i += ratio)
                tail.push(Math.round(Math.max(-1, Math.min(1, samples[Math.floor(i)])) * 32767));
              while (tail.length >= 960) {
                socket.send(window.CareAudioCodec.encode(tail.splice(0, 960)));
              }
            };
            const mute = context.createGain();
            mute.gain.value = 0;
            source.connect(processor);
            processor.connect(mute);
            mute.connect(context.destination);
            recording = true;
            stop.disabled = false;
            status.textContent = '正在录制，最多 30 秒。';
            timer = setTimeout(() => stop.onclick(), 29000);
          } else if (data.type === 'transcript') {
            document.getElementById('message').value = data.text;
            status.textContent = '识别结果：' + data.text;
          } else if (data.type === 'complete') {
            document.getElementById('answer').textContent =
              (data.cached ? '近期只读缓存（' + data.cacheAgeSeconds + ' 秒前）\n' : '') +
              data.content;
            status.textContent = '任务已完成，正在生成本地语音…';
          } else if (data.type === 'audio_end') {
            const length = playback.reduce((sum, frame) => sum + frame.length, 0);
            if (length) {
              const audio = context.createBuffer(1, length, 16000),
                channel = audio.getChannelData(0);
              let offset = 0;
              for (const frame of playback) {
                for (const sample of frame) channel[offset++] = sample / 32768;
              }
              const source = context.createBufferSource();
              source.buffer = audio;
              source.connect(context.destination);
              const playbackContext = context;
              source.onended = () => {
                if (context === playbackContext) close();
              };
              source.start();
            } else await close();
            status.textContent = '本机语音任务已完成。';
          } else if (data.type === 'error') throw Error(data.code);
        } catch (error) {
          status.textContent = '语音任务失败：' + error.message;
          await close();
        }
      };
    } catch (error) {
      status.textContent = error.message;
      await close();
    }
  };
  window.addEventListener('pagehide', () => close());
})();
