const el = (id) => document.getElementById(id);
const pretty = (value) => JSON.stringify(value, null, 2);
let rules = [];
let chatRequest = null;
let pendingVisionRefs = [];
async function api(path, method = 'GET', body) {
  const response = await fetch('/api/' + path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) {
    if (data.path && body?.deviceSpec)
      window.CareJsonEditor.showError(
        el('product-spec'),
        data.path,
        data.error || data.code,
        el('product-result'),
      );
    throw Object.assign(Error(data.error || data.code || response.status), data);
  }
  return data;
}
function handle(operation) {
  return async () => {
    el('notice').textContent = '';
    try {
      await operation();
    } catch (error) {
      el('notice').textContent = error.message;
    }
  };
}
function options(id, entries) {
  el(id).replaceChildren(...entries.map((item) => new Option(item.name || item.id, item.id)));
}
const scope = () => ({ productId: el('product').value, deviceId: el('device').value });
async function devices() {
  const product = el('product').value;
  localStorage.setItem('edge-care-product', product);
  if (!product) {
    options('device', []);
    return;
  }
  options('device', (await api('products/' + encodeURIComponent(product) + '/devices')).devices);
  const selected = localStorage.getItem('edge-care-device:' + product);
  if ([...el('device').options].some((option) => option.value === selected))
    el('device').value = selected;
  el('device').onchange = () =>
    localStorage.setItem('edge-care-device:' + product, el('device').value);
}
function definition() {
  el('definition').value = pretty(rules.find((rule) => rule.id === el('rules').value) || {});
  renderFlow();
}
async function workflows(selected) {
  rules = (await api('workflows')).workflows;
  options('rules', rules);
  if (selected) el('rules').value = selected;
  definition();
}
async function timers() {
  const items = (await api('timers')).timers.filter((timer) => timer.status !== 'deleted');
  el('timers').replaceChildren();
  for (const timer of items) {
    const row = document.createElement('p');
    const due =
      timer.nextRunAt == null
        ? '—'
        : new Intl.DateTimeFormat('zh-CN', {
            dateStyle: 'medium',
            timeStyle: 'short',
            timeZone: timer.timezone,
          }).format(new Date(timer.nextRunAt * 1000));
    row.append(
      timer.instruction + ' · ' + timer.status + ' · ' + due + ' (' + timer.timezone + ') ',
    );
    if (['active', 'paused'].includes(timer.status)) {
      const button = document.createElement('button');
      button.textContent = timer.status === 'active' ? '暂停' : '恢复';
      button.onclick = handle(async () => {
        await api('timers/' + timer.id, 'PATCH', { enabled: timer.status !== 'active' });
        await timers();
      });
      row.append(button);
    }
    const history = document.createElement('button');
    history.textContent = '执行历史';
    history.onclick = handle(async () => {
      el('timer-history').textContent = pretty((await api('timers/' + timer.id + '/runs')).runs);
    });
    row.append(history);
    const remove = document.createElement('button');
    remove.textContent = '删除';
    remove.onclick = handle(async () => {
      if (confirm('删除这个定时任务？执行历史会保留。')) {
        await api('timers/' + timer.id, 'DELETE');
        await timers();
      }
    });
    row.append(remove);
    el('timers').append(row);
  }
}
el('product').onchange = handle(devices);
el('rules').onchange = definition;
el('save').onclick = handle(async () => {
  const data = JSON.parse(el('definition').value);
  try {
    await api('workflows/validate', 'POST', data);
  } catch (error) {
    el('flow-hint').textContent = '校验失败：' + error.message;
    for (const rect of el('flow-canvas').querySelectorAll('rect')) {
      const nodeId = rect.getAttribute('aria-label').split(' ')[0];
      if (error.message.includes(nodeId)) {
        rect.setAttribute('stroke', '#bf3030');
        rect.setAttribute('stroke-width', '4');
        rect.setAttribute('aria-invalid', 'true');
      }
    }
    throw error;
  }
  await api('workflows', 'POST', data);
  await workflows(data.id);
  el('notice').textContent = '工作流已保存';
});
el('history').onclick = handle(async () => {
  el('runs').textContent = pretty(
    (await api('workflows/' + encodeURIComponent(el('rules').value) + '/runs')).runs,
  );
});
el('schedule').onclick = handle(async () => {
  await api('timers', 'POST', {
    ...scope(),
    instruction: el('instruction').value,
    scheduleKind: el('schedule-kind').value,
    scheduleExpr: el('schedule-expression').value,
    timezone: el('schedule-zone').value,
  });
  await timers();
});
el('chat').onclick = handle(async () => {
  el('chat').disabled = true;
  el('vision-upload').disabled = true;
  el('vision-clear').disabled = true;
  el('chat-stop').disabled = false;
  el('answer').textContent = '等待模型响应…';
  try {
    const payload = {
      ...scope(),
      sessionId: 'web',
      ...(pendingVisionRefs.length ? { visionRefs: pendingVisionRefs } : {}),
      ...(el('quick-action').value ? { quickAction: el('quick-action').value } : {}),
      message: el('message').value,
      resumeOnDisconnect: true,
    };
    const signature = JSON.stringify(payload);
    if (!chatRequest || chatRequest.signature !== signature)
      chatRequest = { signature, key: crypto.randomUUID() };
    const response = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Idempotency-Key': chatRequest.key },
      body: signature,
    });
    if (!response.ok) throw Error((await response.json()).error);
    el('answer').textContent = '';
    await window.readCareStream(response, (data) => {
      if (data.type === 'delta' || data.type === 'text_delta')
        el('answer').textContent += data.text;
      else if (data.type === 'tool_start')
        el('answer').textContent += '正在执行：' + data.name + '…\n';
      else if (data.type === 'complete') el('answer').textContent = data.content;
      else if (data.type === 'error') el('answer').textContent += '任务失败：' + data.code + '\n';
    });
    chatRequest = null;
    pendingVisionRefs = [];
    el('vision-image').value = '';
    el('vision-state').textContent = '任务结束，图片已清除。';
  } finally {
    el('chat').disabled = false;
    el('vision-upload').disabled = false;
    el('vision-clear').disabled = false;
    el('chat-stop').disabled = true;
  }
});
handle(async () => {
  options('product', (await api('products')).products);
  const previous = localStorage.getItem('edge-care-product');
  if ([...el('product').options].some((option) => option.value === previous))
    el('product').value = previous;
  if (el('product').value) await devices();
  await workflows();
  await timers();
})();

let cloudRun = sessionStorage.getItem('care-cloud-run');
let cloudKey = null;
async function refreshCloud() {
  const response = await fetch('/api/cloud/roles');
  const data = await response.json();
  if (!response.ok) {
    el('cloud-status').textContent =
      data.code === 'CLOUD_NOT_CONFIGURED'
        ? '云端服务尚未配置 PostgreSQL。'
        : data.error || data.code || '云端状态读取失败';
    el('cloud-submit').disabled = true;
    return;
  }
  el('cloud-submit').disabled = false;
  el('cloud-roles').replaceChildren(
    ...data.roles.map((role) => {
      const row = document.createElement('p');
      row.textContent = role.role + ' · ' + (role.active ? '在线' : '心跳超时') + ' · ' + role.id;
      return row;
    }),
  );
  if (!cloudRun) return;
  const result = await api('cloud/runs/' + encodeURIComponent(cloudRun));
  el('cloud-status').textContent =
    { queued: '等待领取', running: '正在复核', completed: '复核完成', failed: '复核失败' }[
      result.status
    ] || result.status;
  el('cloud-result').textContent = result.result ? pretty(result.result) : '';
}
el('cloud-refresh').onclick = handle(refreshCloud);
el('cloud-message').oninput = () => {
  cloudKey = null;
};
el('cloud-submit').onclick = handle(async () => {
  cloudKey ||= crypto.randomUUID();
  el('cloud-submit').disabled = true;
  try {
    const response = await fetch('/api/cloud/runs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Idempotency-Key': cloudKey },
      body: JSON.stringify({ ...scope(), message: el('cloud-message').value }),
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.error || result.code);
    cloudRun = result.id;
    sessionStorage.setItem('care-cloud-run', cloudRun);
    cloudKey = null;
    await refreshCloud();
  } finally {
    el('cloud-submit').disabled = false;
  }
});
handle(refreshCloud)();
setInterval(() => {
  if (!document.hidden) handle(refreshCloud)();
}, 5000);

let sceneRun = sessionStorage.getItem('care-scene-run');
el('scene-example').onclick = () => {
  el('scene-definition').value = pretty({
    name: '居家照护复核',
    steps: [
      { id: 'observe', ...scope(), message: '调用 inspect_device，说明观测来源与时间。' },
      {
        id: 'review',
        requires: ['observe'],
        ...scope(),
        message: '调用 inspect_device，说明证据是否充分及需要补充的观测。',
      },
    ],
  });
};
el('scene-save').onclick = handle(async () => {
  const result = await api('cloud/scenes/' + encodeURIComponent(el('scene-id').value), 'POST', {
    revision: Number(el('scene-revision').value),
    definition: JSON.parse(el('scene-definition').value),
  });
  el('scene-revision').value = result.revision;
  el('scene-status').textContent = '场景已保存，版本 ' + result.revision;
});
async function refreshScene() {
  if (!sceneRun) {
    el('scene-status').textContent = '尚未运行场景。';
    return;
  }
  const run = await api('cloud/scene-runs/' + encodeURIComponent(sceneRun));
  el('scene-status').textContent =
    { running: '执行中', completed: '已完成', failed: '执行失败' }[run.status] || run.status;
  el('scene-result').textContent = pretty(run.steps);
}
el('scene-run').onclick = handle(async () => {
  const run = await api(
    'cloud/scenes/' + encodeURIComponent(el('scene-id').value) + '/runs',
    'POST',
    {},
  );
  sceneRun = run.id;
  sessionStorage.setItem('care-scene-run', sceneRun);
  await refreshScene();
});
el('scene-refresh').onclick = handle(refreshScene);

let settingsRevision;
async function loadSettings() {
  const current = await api('agent-config');
  settingsRevision = current.revision;
  el('available-tools').textContent = pretty(
    (await api('tool-catalog')).tools.map((tool) => ({
      name: tool.name,
      group: tool.group,
      description: tool.description,
    })),
  );
  const model = current.config.models.agent || {};
  const vision = current.config.models.vision || {};
  el('vision-base').value = vision.baseUrl || '';
  el('vision-name').value = vision.model || '';
  el('vision-key').value = '';
  el('vision-clear-key').checked = false;
  const decision = current.config.models.decision || {};
  el('decision-base').value = decision.baseUrl || '';
  el('decision-name').value = decision.model || '';
  el('decision-key').value = '';
  el('decision-clear-key').checked = false;
  el('model-base').value = model.baseUrl || '';
  el('model-name').value = model.model || '';
  el('model-key').value = '';
  el('voice-fast-status').checked = current.config.voice.fastStatusEnabled !== false;
  el('voice-cache-enabled').checked = current.config.voice.cacheEnabled !== false;
  el('local-speech-enabled').checked = Boolean(
    current.config.voice.enabled && current.config.voice.provider === 'local-whisper',
  );
  el('model-clear-key').checked = false;
  el('restrict-tools').checked = Array.isArray(current.config.permissions.tools);
  el('allowed-tools').value = (current.config.permissions.tools || []).join('\n');
  el('credits-enabled').checked = Boolean(current.config.aiCredits.enabled);
  el('credits-limit').value = current.config.aiCredits.monthlyTokenLimit || 1000000;
  el('credits-input-rate').value = current.config.aiCredits.inputRatePerMillion ?? '';
  el('credits-output-rate').value = current.config.aiCredits.outputRatePerMillion ?? '';
  el('allow-write-file').checked = Boolean(current.config.permissions.writeFile);
  el('allow-execute-command').checked = Boolean(current.config.permissions.executeCommand);
  el('workspace-root').value = current.config.permissions.workspaceRoot || '';
  el('command-allowlist').value = (current.config.permissions.commandAllowlist || []).join('\n');
  el('settings-status').textContent =
    (model.hasApiKey ? '已保存加密密钥。' : '尚未保存密钥。') +
    (current.environmentOverrides.length
      ? ' 环境变量覆盖：' + current.environmentOverrides.join(', ')
      : '') +
    (current.issues.length ? ' 配置已回退：' + current.issues.join('; ') : '');
}
el('settings-reload').onclick = handle(loadSettings);
el('settings-save').onclick = handle(async () => {
  const agent = {
    baseUrl: el('model-base').value.trim(),
    model: el('model-name').value.trim(),
    apiKey: el('model-clear-key').checked ? null : el('model-key').value,
  };
  const names = [...new Set(el('allowed-tools').value.split(/\s+/).filter(Boolean))];
  const permissions = {
    tools: el('restrict-tools').checked ? names : null,
    writeFile: el('allow-write-file').checked,
    executeCommand: el('allow-execute-command').checked,
    workspaceRoot: el('workspace-root').value.trim(),
    commandAllowlist: [
      ...new Set(
        el('command-allowlist')
          .value.split('\n')
          .map((value) => value.trim())
          .filter(Boolean),
      ),
    ],
  };
  await api('agent-config', 'PATCH', {
    revision: settingsRevision,
    config: {
      models: {
        agent,
        vision: {
          baseUrl: el('vision-base').value.trim(),
          model: el('vision-name').value.trim(),
          apiKey: el('vision-clear-key').checked ? null : el('vision-key').value,
        },
        decision: {
          baseUrl: el('decision-base').value.trim(),
          model: el('decision-name').value.trim(),
          apiKey: el('decision-clear-key').checked ? null : el('decision-key').value,
        },
      },
      permissions,
      aiCredits: {
        enabled: el('credits-enabled').checked,
        monthlyTokenLimit: Number(el('credits-limit').value),
        inputRatePerMillion:
          el('credits-input-rate').value === '' ? null : Number(el('credits-input-rate').value),
        outputRatePerMillion:
          el('credits-output-rate').value === '' ? null : Number(el('credits-output-rate').value),
      },
      voice: {
        enabled: el('local-speech-enabled').checked,
        provider: 'local-whisper',
        cacheEnabled: el('voice-cache-enabled').checked,
        fastStatusEnabled: el('voice-fast-status').checked,
        model: 'tiny',
      },
    },
  });
  await loadSettings();
  el('notice').textContent = '配置已保存，模型和权限将在下一回合生效。';
});
handle(loadSettings)();

async function reloadProducts(selected) {
  options('product', (await api('products')).products);
  if (selected) el('product').value = selected;
  await devices();
}
const productSpec = () => JSON.parse(el('product-spec').value);
el('product-load').onclick = handle(async () => {
  const product = (await api('products/' + encodeURIComponent(scope().productId))).product;
  el('product-edit-id').value = product.id;
  el('product-spec').value = pretty(product.deviceSpec);
});
el('product-validate').onclick = handle(async () => {
  await api('products/validate', 'POST', { deviceSpec: productSpec() });
  el('product-spec').removeAttribute('aria-invalid');
  el('product-result').textContent = '模型校验通过';
});
el('product-create').onclick = handle(async () => {
  const id = el('product-edit-id').value.trim();
  await api('products', 'POST', { id, deviceSpec: productSpec() });
  await reloadProducts(id);
  el('product-result').textContent = '产品已创建';
});
el('product-update').onclick = handle(async () => {
  const id = scope().productId;
  await api('products/' + encodeURIComponent(id), 'PATCH', { deviceSpec: productSpec() });
  await reloadProducts(id);
  el('product-result').textContent = '产品已更新';
});
el('product-delete').onclick = handle(async () => {
  const id = scope().productId;
  if (!id || !confirm('删除产品 ' + id + ' 及其关联设备、工作流和定时器？')) return;
  await api('products/' + encodeURIComponent(id), 'DELETE');
  await reloadProducts();
  el('product-result').textContent = '产品已删除';
});
el('device-create').onclick = handle(async () => {
  await api('products/' + encodeURIComponent(scope().productId) + '/devices', 'POST', {
    deviceId: el('device-create-id').value.trim(),
  });
  await devices();
});
el('device-delete').onclick = handle(async () => {
  const selected = scope();
  if (!selected.deviceId || !confirm('删除设备 ' + selected.deviceId + '？')) return;
  await api(
    'products/' +
      encodeURIComponent(selected.productId) +
      '/devices/' +
      encodeURIComponent(selected.deviceId),
    'DELETE',
  );
  await devices();
});

el('agents-refresh').onclick = handle(async () => {
  el('agents-list').textContent = pretty((await api('a2a/agents')).agents);
});
el('peer-allow').onclick = handle(async () => {
  await api('a2a/policy', 'POST', {
    agentId: el('peer-agent').value.trim(),
    productId: el('peer-product').value.trim(),
    deviceId: el('peer-device').value.trim(),
  });
  el('peer-result').textContent = '作用域授权已保存';
});
el('peer-call').onclick = handle(async () => {
  el('peer-result').textContent = pretty(
    await api('a2a/call', 'POST', {
      agentId: el('peer-agent').value.trim(),
      message: el('peer-message').value,
    }),
  );
});
el('diagnostics-refresh').onclick = handle(async () => {
  const health = await (await fetch('/health')).json(),
    ready = await (await fetch('/readyz')).json();
  el('diagnostics-result').textContent = pretty({ health, ready });
});

el('product-draft').onclick = handle(async () => {
  el('product-draft').disabled = true;
  try {
    const result = await api('products/draft', 'POST', {
      description: el('product-description').value,
    });
    el('product-spec').value = pretty(result.deviceSpec);
    el('product-result').textContent = '草稿已生成，尚未保存，请检查模型。';
  } finally {
    el('product-draft').disabled = false;
  }
});
el('product-spec').value = pretty(JSON.parse(el('product-spec').value));

function renderFlow() {
  const canvas = el('flow-canvas');
  canvas.replaceChildren();
  try {
    const definition = JSON.parse(el('definition').value),
      flow = definition.flow;
    const nodes = [
      { id: 'trigger', type: 'trigger' },
      ...(flow?.steps ||
        (definition.actions || []).map((action, index) => ({
          id: 'step-' + index,
          type: action.type,
        }))),
    ];
    if (nodes.length > 101) throw Error('节点数量超过 100');
    const edges =
      flow?.edges || nodes.slice(1).map((node, index) => ({ from: nodes[index].id, to: node.id }));
    const height = Math.max(150, Math.ceil(nodes.length / 3) * 130);
    canvas.setAttribute('viewBox', '0 0 760 ' + height);
    const points = new Map(
      nodes.map((node, index) => [
        node.id,
        { x: 20 + (index % 3) * 250, y: 20 + Math.floor(index / 3) * 130 },
      ]),
    );
    const svg = (tag, attributes, text) => {
      const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
      if (text !== undefined) node.textContent = text;
      canvas.append(node);
      return node;
    };
    for (const edge of edges) {
      const from = points.get(edge.from),
        to = points.get(edge.to);
      if (!from || !to) continue;
      const sameRow = from.y === to.y;
      svg('line', {
        x1: from.x + (sameRow ? 220 : 110),
        y1: from.y + (sameRow ? 35 : 70),
        x2: to.x + (sameRow ? 0 : 110),
        y2: to.y + (sameRow ? 35 : 0),
        stroke: 'currentColor',
        'stroke-width': 1.5,
      });
      if (edge.sourcePort)
        svg(
          'text',
          {
            x: (from.x + to.x) / 2 + 115,
            y: (from.y + to.y) / 2 + 35,
            fill: 'currentColor',
            'font-size': 12,
          },
          edge.sourcePort,
        );
    }
    for (const node of nodes) {
      const point = points.get(node.id),
        rect = svg('rect', {
          x: point.x,
          y: point.y,
          width: 220,
          height: 70,
          rx: 10,
          fill: 'var(--card)',
          stroke: 'var(--purple)',
          tabindex: 0,
          role: 'button',
          'aria-label': node.id + ' ' + node.type,
        });
      svg(
        'text',
        { x: point.x + 12, y: point.y + 27, fill: 'var(--ink)', 'font-size': 14 },
        node.id,
      );
      svg(
        'text',
        { x: point.x + 12, y: point.y + 50, fill: 'var(--muted)', 'font-size': 12 },
        node.type,
      );
      const locate = () => {
        const dialog = el('flow-node-dialog');
        const value =
          node.id === 'trigger'
            ? definition.trigger
            : flow
              ? flow.steps.find((item) => item.id === node.id)
              : definition.actions[Number(node.id.slice(5))];
        el('flow-node-title').textContent = '配置 ' + node.id;
        el('flow-node-config').value = pretty(value);
        el('flow-node-error').textContent = '';
        const renderFields = (configuration) => {
          el('flow-node-fields').replaceChildren();
          for (const [key, initial] of Object.entries(configuration)) {
            const label = document.createElement('label');
            const control = document.createElement(
              typeof initial === 'object' ? 'textarea' : 'input',
            );
            label.textContent =
              {
                id: '节点编号',
                type: '节点类型',
                kind: '触发类型',
                message: '消息内容',
                instruction: '任务说明',
                mode: '匹配方式',
                description: '说明',
                deviceId: '设备编号',
                productId: '产品编号',
                action: '动作',
                conditions: '条件',
                cases: '分支',
                agent: 'Agent配置',
                decision: '决策配置',
              }[key] || key;
            control.id = 'flow-field-' + key;
            if (typeof initial === 'boolean') {
              control.type = 'checkbox';
              control.checked = initial;
            } else {
              control.value = typeof initial === 'object' ? pretty(initial) : String(initial);
              if (typeof initial === 'number') control.type = 'number';
            }
            if (key === 'id') control.readOnly = true;
            control.oninput = () => {
              try {
                const edited = JSON.parse(el('flow-node-config').value);
                edited[key] =
                  typeof initial === 'object'
                    ? JSON.parse(control.value)
                    : typeof initial === 'boolean'
                      ? control.checked
                      : typeof initial === 'number'
                        ? Number(control.value)
                        : control.value;
                control.setCustomValidity('');
                el('flow-node-config').value = pretty(edited);
                el('flow-node-error').textContent = '';
              } catch {
                control.setCustomValidity('请填写有效JSON');
                el('flow-node-error').textContent = '请检查 ' + key + ' 的格式';
              }
            };
            label.append(control);
            el('flow-node-fields').append(label);
          }
        };
        renderFields(value);
        el('flow-node-config').oninput = () => {
          try {
            renderFields(JSON.parse(el('flow-node-config').value));
          } catch {
            /* Apply reports incomplete JSON. */
          }
        };
        el('flow-node-advanced').open = false;
        el('flow-node-apply').onclick = () => {
          try {
            if (
              ![...el('flow-node-fields').querySelectorAll('input,textarea')].every((field) =>
                field.reportValidity(),
              )
            )
              return;
            const updated = JSON.parse(el('flow-node-config').value);
            if (!updated || Array.isArray(updated) || typeof updated !== 'object')
              throw Error('请输入配置对象');
            if (node.id === 'trigger') definition.trigger = updated;
            else if (flow) {
              if (updated.id !== node.id) throw Error('节点编号不可在配置面板修改');
              flow.steps[flow.steps.findIndex((item) => item.id === node.id)] = updated;
            } else definition.actions[Number(node.id.slice(5))] = updated;
            el('definition').value = pretty(definition);
            dialog.close();
            renderFlow();
          } catch (error) {
            el('flow-node-error').textContent = error.message;
          }
        };
        el('flow-node-close').onclick = () => dialog.close();
        dialog.showModal();
      };
      rect.onclick = locate;
      rect.onkeydown = (event) => {
        if (event.key === 'Enter') locate();
      };
    }
    el('flow-hint').textContent = '点击节点打开配置面板；保存前会由服务端校验图结构。';
  } catch (error) {
    el('flow-hint').textContent = '无法预览：' + error.message;
  }
}
el('flow-preview').onclick = renderFlow;

el('workflow-new').onclick = () => {
  el('definition').value = pretty({
    id: 'workflow-' + Date.now(),
    name: '新的设备工作流',
    enabled: false,
    productId: scope().productId,
    trigger: { kind: 'telemetry', deviceId: scope().deviceId },
    actions: [{ type: 'log_event', message: '收到设备 {{deviceId}} 的新观测' }],
  });
  el('notice').textContent = '新工作流草稿，尚未保存';
  renderFlow();
};
el('workflow-toggle').onclick = handle(async () => {
  const rule = rules.find((rule) => rule.id === el('rules').value);
  if (!rule) throw Error('请先保存或选择工作流');
  await api('workflows/' + encodeURIComponent(rule.id), 'PATCH', { enabled: !rule.enabled });
  await workflows(rule.id);
});
el('workflow-delete').onclick = handle(async () => {
  const id = el('rules').value;
  if (!id || !confirm('删除工作流 ' + id + '？运行历史会保留。')) return;
  await api('workflows/' + encodeURIComponent(id), 'DELETE');
  await workflows();
});
el('schedule-kind').onchange = () => {
  el('schedule-expression').value = {
    interval: '3600s',
    cron: '0 8 * * *',
    once: new Date(Date.now() + 3600000).toISOString(),
  }[el('schedule-kind').value];
};

el('decision-run').onclick = handle(async () => {
  if (!confirm('按所选设备的命令模型执行最多 5 步决策？')) return;
  el('decision-run').disabled = true;
  try {
    const selected = scope();
    el('decision-result').textContent = pretty(
      await api(
        'products/' +
          encodeURIComponent(selected.productId) +
          '/devices/' +
          encodeURIComponent(selected.deviceId) +
          '/decide',
        'POST',
        { instruction: el('decision-instruction').value },
      ),
    );
  } finally {
    el('decision-run').disabled = false;
  }
});

el('device-sdk-download').onclick = handle(async () => {
  const id = scope().productId;
  if (!id) throw Error('请先选择产品');
  const response = await fetch(
    '/api/products/' +
      encodeURIComponent(id) +
      '/device-sdk?language=' +
      encodeURIComponent(el('sdk-language').value),
  );
  if (!response.ok) throw Error('设备 SDK 生成失败');
  const url = URL.createObjectURL(await response.blob()),
    link = document.createElement('a');
  link.href = url;
  link.download = id + '-' + el('sdk-language').value + '-virtual-device-sdk.zip';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

el('tags-load').onclick = handle(async () => {
  const selected = scope();
  el('device-tags').value = (
    await api(
      'products/' +
        encodeURIComponent(selected.productId) +
        '/devices/' +
        encodeURIComponent(selected.deviceId) +
        '/tags',
    )
  ).tags.join(', ');
});
el('tags-save').onclick = handle(async () => {
  const selected = scope();
  await api(
    'products/' +
      encodeURIComponent(selected.productId) +
      '/devices/' +
      encodeURIComponent(selected.deviceId) +
      '/tags',
    'PUT',
    {
      tags: el('device-tags')
        .value.split(/[,，]/)
        .map((value) => value.trim())
        .filter(Boolean),
    },
  );
  el('product-result').textContent = '设备标签已保存';
});
el('product-versions').onclick = handle(async () => {
  el('version-history').textContent = pretty(
    (await api('products/' + encodeURIComponent(scope().productId) + '/versions')).versions,
  );
});
el('product-publish').onclick = handle(async () => {
  await api('products/' + encodeURIComponent(scope().productId) + '/publish', 'POST', {});
  el('product-result').textContent = '当前模型已发布';
});

el('chat-stop').onclick = handle(async () => {
  await api('sessions/web/interrupt', 'POST', {});
  el('chat-stop').disabled = true;
  el('notice').textContent = '已请求中断；已完成的设备动作不会回滚。';
});

async function refreshApprovals() {
  const { approvals } = await api('tool-approvals');
  el('pending-approvals').replaceChildren();
  if (!approvals.length) el('pending-approvals').textContent = '暂无待审批请求。';
  for (const item of approvals) {
    const section = document.createElement('section');
    const title = document.createElement('h3');
    title.textContent = item.tool + ' · ' + item.productId + '/' + item.deviceId;
    const details = document.createElement('pre');
    details.textContent = pretty({ workspaceRoot: item.workspaceRoot, ...item.arguments });
    section.append(title, details);
    for (const [approved, label] of [
      [false, '拒绝'],
      [true, '批准并执行'],
    ]) {
      const button = document.createElement('button');
      button.textContent = label;
      button.onclick = handle(async () => {
        button.disabled = true;
        try {
          const result = await api('tool-approvals/' + item.approvalId, 'PATCH', { approved });
          el('notice').textContent = pretty(result);
          await refreshApprovals();
        } finally {
          button.disabled = false;
        }
      });
      section.append(button);
    }
    el('pending-approvals').append(section);
  }
}
el('approvals-reload').onclick = handle(refreshApprovals);
handle(refreshApprovals)();

el('voice-send').onclick = handle(async () => {
  if (
    !window.sendVoiceTask ||
    !(await window.sendVoiceTask({ ...scope(), message: el('message').value }))
  )
    throw Error('语音服务未启用，请使用发送文字任务。');
});

el('prompt-task-run').onclick = handle(async () => {
  el('prompt-task-run').disabled = true;
  try {
    const result = await api('prompt-tasks', 'POST', {
      promptTask: el('prompt-task').value,
      tools: 'none',
      message: el('product-description').value,
    });
    el('prompt-task-result').textContent = pretty(result.result);
    if (result.promptTask === 'device.modeling') el('product-spec').value = pretty(result.result);
  } finally {
    el('prompt-task-run').disabled = false;
  }
});

el('vision-upload').onclick = handle(async () => {
  const files = [...el('vision-image').files];
  if (!files.length || files.length > 3) throw Error('请选择1–3张图片');
  if (
    files.some(
      (file) => !['image/jpeg', 'image/png'].includes(file.type) || file.size > 6 * 1024 * 1024,
    )
  )
    throw Error('只支持每张不超过6MiB的JPEG或PNG');
  el('vision-upload').disabled = true;
  try {
    await api('vision/frames', 'DELETE');
    pendingVisionRefs = [];
    for (const file of files) {
      const response = await fetch('/api/vision/frames', {
        method: 'POST',
        headers: { 'Content-Type': file.type },
        body: file,
      });
      const result = await response.json();
      if (!response.ok) throw Error(result.error || result.code);
      pendingVisionRefs.push({ frameId: result.id });
    }
    el('quick-action').value = '';
    el('vision-state').textContent =
      '已暂存' + pendingVisionRefs.length + '张图片，随下一次文字任务分析。';
  } catch (error) {
    pendingVisionRefs = [];
    await api('vision/frames', 'DELETE');
    throw error;
  } finally {
    el('vision-upload').disabled = false;
  }
});
el('vision-clear').onclick = handle(async () => {
  await api('vision/frames', 'DELETE');
  pendingVisionRefs = [];
  chatRequest = null;
  el('vision-image').value = '';
  el('vision-state').textContent = '已清除图片。';
});
