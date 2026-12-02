/* Resume only an existing run. Never repeat a POST after a lost connection. */
window.readCareStream = async (initialResponse, onEvent) => {
  let response = initialResponse;
  const run = response.headers.get('X-Run-ID');
  let cursor = 0;
  let complete = false;
  for (let attempt = 0; attempt < 4; attempt++) {
    try {
      if (!response.ok) throw Error('对话请求失败：' + response.status);
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let pending = '';
      try {
        while (!complete) {
          const { value, done } = await reader.read();
          pending += decoder.decode(value, { stream: !done });
          while (true) {
            const end = pending.indexOf('\n\n');
            if (end < 0) break;
            const frame = pending.slice(0, end);
            pending = pending.slice(end + 2);
            const lines = frame.split('\n');
            const id = Number(lines.find((line) => line.startsWith('id: '))?.slice(4));
            const data = lines
              .filter((line) => line.startsWith('data: '))
              .map((line) => line.slice(6))
              .join('\n');
            if (!data || !Number.isSafeInteger(id) || id <= cursor) continue;
            const event = JSON.parse(data);
            cursor = id;
            onEvent(event);
            if (event.type === 'complete' || event.type === 'error') complete = true;
          }
          if (done) break;
        }
      } finally {
        await reader.cancel().catch(() => {});
        reader.releaseLock();
      }
      if (complete) return;
    } catch (error) {
      if (!run || attempt === 3) throw error;
    }
    if (!run || attempt === 3) throw Error('连接已中断，无法确认任务最终状态');
    await new Promise((resolve) => setTimeout(resolve, 250 * 2 ** attempt));
    try {
      response = await fetch(
        '/api/chat?runId=' + encodeURIComponent(run) + '&resumeOnDisconnect=1',
        { headers: { 'Last-Event-ID': String(cursor) } },
      );
    } catch (error) {
      if (attempt === 2) throw error;
      response = { ok: false, status: 0 };
    }
  }
};
