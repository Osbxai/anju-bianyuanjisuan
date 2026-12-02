/* 16 kHz PCM16 payload; type/reserved/u16 big-endian length header. */
window.CareAudioCodec = {
  encode(samples) {
    if (samples.length !== 960) throw Error('语音音频帧长度错误');
    const frame = new DataView(new ArrayBuffer(1924));
    frame.setUint8(0, 1);
    frame.setUint8(1, 0);
    frame.setUint16(2, 1920, false);
    for (let index = 0; index < samples.length; index++) {
      if (!Number.isInteger(samples[index]) || samples[index] < -32768 || samples[index] > 32767)
        throw Error('语音采样数据错误');
      frame.setInt16(4 + index * 2, samples[index], true);
    }
    return frame.buffer;
  },
  decode(buffer) {
    const frame = new DataView(buffer);
    const size = frame.byteLength - 4;
    if (
      size < 2 ||
      size > 1920 ||
      size % 2 ||
      frame.getUint8(0) !== 2 ||
      frame.getUint8(1) !== 0 ||
      frame.getUint16(2, false) !== size
    )
      throw Error('语音音频帧格式错误');
    const samples = new Int16Array(size / 2);
    for (let index = 0; index < samples.length; index++)
      samples[index] = frame.getInt16(4 + index * 2, true);
    return samples;
  },
};
