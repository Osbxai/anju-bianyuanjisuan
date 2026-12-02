/* Conservative help intent; provisional browser transcripts never cause actions. */
(() => {
  const help = /救命|摔倒|跌倒|帮帮我|需要帮助|不舒服|好疼|(?:很|好)痛|出事|报警|\bhelp\b/i;
  const negated =
    /(?:(?:没(?:有)?|不是)(?:摔倒|跌倒|出事|不舒服|需要帮助|求助|求救)|不需要(?:任何)?(?:帮助|帮忙|报警)|(?:不(?:要|用|必)|无需|别(?:再)?)(?:报警|帮助|帮忙|求助)|不(?:痛|疼)|(?:don't|do not|no need|not)\b)/i;
  const quoted = /例如|比如|假设|测试|练习|这句话|这个词|如果/i;
  function isExplicitHelp(text) {
    if (typeof text !== 'string' || !text.trim() || text.trim().length > 200) return false;
    return text
      .split(/[，。！？,!?;；\n]|但是|但|不过/)
      .some((clause) => help.test(clause) && !negated.test(clause) && !quoted.test(clause));
  }
  function finalTranscript(event) {
    return Array.from(event.results)
      .slice(event.resultIndex ?? 0)
      .filter((result) => result.isFinal)
      .map((result) => result[0]?.transcript || '')
      .join(' ')
      .trim();
  }
  globalThis.CareVoiceHelp = { isExplicitHelp, finalTranscript };
})();
