import assert from 'node:assert/strict';
import test from 'node:test';
import '../demo_frontend/voice_help.js';
const { isExplicitHelp, finalTranscript } = globalThis.CareVoiceHelp;
test('voice help rejects negated and hypothetical statements', () => {
  for (const text of [
    '我没有摔倒，不需要帮助，不用报警',
    '我不痛',
    '测试一下救命这个词',
    '如果我摔倒了怎么办',
    'no need to help',
    '不要报警',
  ])
    assert.equal(isExplicitHelp(text), false, text);
  for (const text of [
    '救命',
    '我摔倒了',
    '需要帮助',
    '我不舒服',
    '我没有力气了救命',
    '我没摔倒，但是现在需要帮助',
  ])
    assert.equal(isExplicitHelp(text), true, text);
});
test('voice help only reads newly finalized results', () => {
  const result = (text, final) => Object.assign([{ transcript: text }], { isFinal: final });
  assert.equal(finalTranscript({ resultIndex: 0, results: [result('救命', false)] }), '');
  assert.equal(
    finalTranscript({
      resultIndex: 1,
      results: [result('救命', true), result('我没有摔倒', true)],
    }),
    '我没有摔倒',
  );
});
