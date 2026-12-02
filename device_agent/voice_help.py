"""Conservative explicit-help intent gate, shared by HTTP and MQTT ingress."""

import re

_HELP = re.compile(
    r"救命|摔倒|跌倒|帮帮我|需要帮助|不舒服|好疼|(?:很|好)痛|出事|报警|\bhelp\b", re.I
)
_NEGATED = re.compile(
    r"(?:(?:没(?:有)?|不是)(?:摔倒|跌倒|出事|不舒服|需要帮助|求助|求救)|不需要(?:任何)?(?:帮助|帮忙|报警)|(?:不(?:要|用|必)|无需|别(?:再)?)(?:报警|帮助|帮忙|求助)|不(?:痛|疼)|(?:don\x27t|do not|no need|not)\b)",
    re.I,
)
_QUOTED = re.compile(r"例如|比如|假设|测试|练习|这句话|这个词|如果", re.I)


def is_explicit_help(text):
    if not isinstance(text, str) or not 0 < len(text.strip()) <= 200:
        return False
    # A negated or hypothetical clause must not trigger an irreversible alert.
    # A separate affirmative clause ("我没摔倒，但是现在需要帮助") may still qualify.
    return any(
        _HELP.search(clause) and not _NEGATED.search(clause) and not _QUOTED.search(clause)
        for clause in re.split(r"[，。！？,!?;；\n]|但是|但|不过", text)
    )
