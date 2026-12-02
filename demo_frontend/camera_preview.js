/* Live video stays independent of slow inference. No frame recording. */
(() => {
  class CameraPreview {
    constructor(video, canvas, wrapper, drawOverlay, options = {}) {
      this.video = video;
      this.canvas = canvas;
      this.wrapper = wrapper;
      this.drawOverlay = drawOverlay;
      this.context = canvas.getContext('2d', { alpha: true, willReadFrequently: true });
      this.raf = options.raf || ((callback) => requestAnimationFrame(callback));
      this.cancel = options.cancel || ((id) => cancelAnimationFrame(id));
      this.now = options.now || (() => performance.now());
      this.ttl = options.ttl ?? 1200;
      this.frameId = null;
      this.active = false;
      this.epoch = 0;
      this.vision = null;
      this.capturedAt = 0;
      this.compatible = false;
      this.showSkeleton = true;
    }
    start() {
      this.stop();
      this.active = true;
      const epoch = this.epoch;
      this.wrapper.hidden = false;
      this.video.hidden = false;
      this.canvas.hidden = false;
      const tick = () => {
        if (!this.active || epoch !== this.epoch) return;
        this.paint();
        this.frameId = this.raf(tick);
      };
      this.frameId = this.raf(tick);
    }
    update(vision, capturedAt) {
      this.vision = vision;
      this.capturedAt = capturedAt;
    }
    paint(copyVideo = false) {
      const video = this.video;
      if (video.readyState < 2 || !video.videoWidth || !video.videoHeight) return false;
      const width = Math.min(640, video.videoWidth);
      const height = Math.max(1, Math.round((width * video.videoHeight) / video.videoWidth));
      if (this.canvas.width !== width) this.canvas.width = width;
      if (this.canvas.height !== height) this.canvas.height = height;
      this.wrapper.style.aspectRatio = `${video.videoWidth}/${video.videoHeight}`;
      this.context.clearRect(0, 0, width, height);
      if (copyVideo || this.compatible) this.context.drawImage(video, 0, 0, width, height);
      if (this.showSkeleton && this.vision && this.now() - this.capturedAt <= this.ttl) {
        this.drawOverlay(this.vision);
      }
      return true;
    }
    stop(keepFrame = false) {
      this.active = false;
      this.epoch++;
      if (this.frameId !== null) this.cancel(this.frameId);
      this.frameId = null;
      const frozen = keepFrame && this.paint(true);
      if (!frozen) this.context.clearRect(0, 0, this.canvas.width, this.canvas.height);
      this.wrapper.hidden = !frozen;
      this.canvas.hidden = !frozen;
      this.vision = null;
    }
  }
  globalThis.CareCameraPreview = { CameraPreview };
})();
