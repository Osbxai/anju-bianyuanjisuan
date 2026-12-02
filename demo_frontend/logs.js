let before = 0;
let historyMode = false;
let busy = false;
async function load(older = false) {
  if (busy) return;
  busy = true;
  try {
    const url = '/api/logs?lines=50' + (older ? '&beforeId=' + before : '');
    const response = await fetch(url);
    if (response.status === 401) return location.assign('/login');
    if (!response.ok) throw Error();
    const { logs } = await response.json();
    if (older && !logs.length) {
      document.querySelector('#older').hidden = true;
      return;
    }
    historyMode = older;
    document.querySelector('#rows').replaceChildren(
      ...logs.map((log) => {
        const row = document.createElement('tr');
        for (const value of [
          log.recorded_at,
          log.kind === 'command' ? '设备命令' : '工作流',
          log.reference,
          log.status,
        ]) {
          row.insertCell().textContent = value;
        }
        return row;
      }),
    );
    before = logs.at(-1)?.id || 0;
    document.querySelector('#older').hidden = logs.length < 50;
    document.querySelector('#feedback').textContent = logs.length
      ? ''
      : '暂无记录。设备命令或工作流结束后会显示在这里。';
  } catch {
    document.querySelector('#feedback').textContent = '读取日志失败。';
  } finally {
    busy = false;
  }
}
document.querySelector('#older').onclick = () => load(true);
document.querySelector('#latest').onclick = () => load();
setInterval(() => {
  if (!historyMode && !document.hidden) load();
}, 2000);
load();
