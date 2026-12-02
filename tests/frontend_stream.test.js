import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

test('SSE reconnect resumes existing run and ignores replayed events', async () => {
  const requests = [],
    received = [];
  const reply = (text) => new Response(text, { headers: { 'X-Run-ID': 'existing-run' } });
  const context = {
    window: {},
    TextDecoder,
    Number,
    Error,
    JSON,
    encodeURIComponent,
    Promise,
    setTimeout: (fn) => fn(),
    fetch: async (url, options) => {
      requests.push({ url, options });
      return reply(
        'id: 1\ndata: {"type":"tool_start","name":"inspect_device"}\n\nid: 2\ndata: {"type":"complete","content":"已检查"}\n\n',
      );
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync('demo_frontend/sse.js', 'utf8'), context);
  await context.window.readCareStream(
    reply('id: 1\ndata: {"type":"tool_start","name":"inspect_device"}\n\n'),
    (event) => received.push(event),
  );
  assert.equal(received.length, 2);
  assert.equal(received[1].content, '已检查');
  assert.equal(requests.length, 1);
  assert.equal(requests[0].options.headers['Last-Event-ID'], '1');
  assert.ok(requests[0].url.startsWith('/api/chat?runId='));
});

test('temporary reconnect failure retries GET without repeating POST', async () => {
  let attempts = 0;
  const context = {
    window: {},
    TextDecoder,
    Number,
    Error,
    JSON,
    encodeURIComponent,
    Promise,
    setTimeout: (fn) => fn(),
    fetch: async () => {
      attempts++;
      if (attempts === 1) throw Error('temporary network failure');
      return new Response('id: 1\ndata: {"type":"complete","content":"done"}\n\n');
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync('demo_frontend/sse.js', 'utf8'), context);
  await context.window.readCareStream(
    new Response('', { headers: { 'X-Run-ID': 'existing-run' } }),
    () => {},
  );
  assert.equal(attempts, 2);
});

test('audio frames use a big-endian header and little-endian PCM samples', () => {
  const context = { window: {}, DataView, ArrayBuffer, Int16Array, Number, Error };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync('demo_frontend/audio_codec.js', 'utf8'), context);
  const codec = context.window.CareAudioCodec;
  const samples = new Int16Array(960);
  samples[0] = -32768;
  samples[1] = 32767;
  const frame = codec.encode(samples),
    view = new DataView(frame);
  assert.deepEqual(Array.from(new Uint8Array(frame, 0, 4)), [1, 0, 7, 128]);
  assert.equal(view.getInt16(4, true), -32768);
  assert.equal(view.getInt16(6, true), 32767);
  view.setUint8(0, 2);
  assert.deepEqual(Array.from(codec.decode(frame).slice(0, 2)), [-32768, 32767]);
  view.setUint16(2, 1920, true);
  assert.throws(() => codec.decode(frame), /音频帧/);
  assert.throws(() => codec.encode(new Int16Array(1)), /音频帧/);
});

test('JSON field paths locate nested siblings, escaped keys, array indices and missing fields', () => {
  const context = { window: {}, JSON, Map, Error };
  vm.runInNewContext(fs.readFileSync('demo_frontend/json_editor.js', 'utf8'), context);
  const text = JSON.stringify(
    {
      commands: {
        alpha: { parameters: { on: { type: 'bool' } } },
        beta: { parameters: { on: { type: 'invalid' } } },
      },
      'quoted"key': { value: 1 },
      rows: [{ name: 'fixture' }],
    },
    null,
    2,
  );
  const find = context.window.CareJsonEditor.findPath;
  const result = find(text, 'commands.beta.parameters.on.type');
  assert.equal(text.slice(result.start, result.end), '"type"');
  assert.ok(result.start > text.indexOf('"beta"'));
  assert.equal(result.line, text.slice(0, result.start).split('\n').length);
  assert.equal(
    text.slice(
      find(text, 'commands.beta.parameters.on.required').start,
      find(text, 'commands.beta.parameters.on.required').end,
    ),
    '"on"',
  );
  assert.equal(
    text.slice(find(text, 'rows.0.name').start, find(text, 'rows.0.name').end),
    '"name"',
  );
  assert.equal(
    text.slice(find(text, 'quoted"key.value').start, find(text, 'quoted"key.value').end),
    '"value"',
  );
});
