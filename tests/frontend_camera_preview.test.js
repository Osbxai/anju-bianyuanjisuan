import assert from 'node:assert/strict';
import test from 'node:test';
import '../demo_frontend/camera_preview.js';
const { CameraPreview } = globalThis.CareCameraPreview;
function fixture() {
  const calls = { copies: 0, clears: 0, overlays: 0, scheduled: [], cancelled: [] };
  const ctx = { clearRect: () => calls.clears++, drawImage: () => calls.copies++ };
  const video = { readyState: 4, videoWidth: 1280, videoHeight: 720, hidden: true };
  const canvas = { width: 640, height: 480, hidden: true, getContext: () => ctx };
  const wrapper = { hidden: true, style: {} };
  let clock = 0;
  const preview = new CameraPreview(video, canvas, wrapper, () => calls.overlays++, {
    now: () => clock,
    raf: (callback) => {
      calls.scheduled.push(callback);
      return calls.scheduled.length;
    },
    cancel: (id) => calls.cancelled.push(id),
  });
  return {
    preview,
    video,
    canvas,
    wrapper,
    calls,
    clock: (value) => {
      clock = value;
    },
  };
}
test('native preview runs while inference is pending without copying video into canvas', () => {
  const f = fixture();
  f.preview.start();
  for (let i = 0; i < 5; i++) f.calls.scheduled[i]();
  assert.equal(f.video.hidden, false);
  assert.equal(f.wrapper.hidden, false);
  assert.equal(f.calls.copies, 0);
  assert.equal(f.calls.overlays, 0);
  assert.deepEqual([f.canvas.width, f.canvas.height], [640, 360]);
  assert.equal(f.wrapper.style.aspectRatio, '1280/720');
});
test('stale inference overlays are cleared without stopping the live video', () => {
  const f = fixture();
  f.preview.start();
  f.preview.update({ keypoints: [] }, 0);
  f.preview.paint();
  assert.equal(f.calls.overlays, 1);
  f.clock(2000);
  f.preview.paint();
  assert.equal(f.calls.overlays, 1);
  assert.equal(f.video.hidden, false);
  f.preview.showSkeleton = false;
  f.clock(0);
  f.preview.paint();
  assert.equal(f.calls.overlays, 1);
});
test('compatibility mode and final-frame freeze copy pixels only when requested', () => {
  const f = fixture();
  f.preview.start();
  f.preview.compatible = true;
  f.preview.paint();
  assert.equal(f.calls.copies, 1);
  f.preview.stop(true);
  assert.equal(f.calls.copies, 2);
  assert.equal(f.wrapper.hidden, false);
  assert.equal(f.preview.active, false);
});
test('old animation callbacks cannot restart a stopped or replaced camera session', () => {
  const f = fixture();
  f.preview.start();
  const old = f.calls.scheduled[0];
  f.preview.stop();
  f.preview.start();
  const count = f.calls.scheduled.length;
  old();
  assert.equal(f.calls.scheduled.length, count);
  f.preview.stop();
  f.calls.scheduled.at(-1)();
  assert.equal(f.calls.scheduled.length, count);
  assert.equal(f.wrapper.hidden, true);
});
