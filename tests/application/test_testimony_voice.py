from __future__ import annotations

import pytest

from world_engine.adapters.models.errors import ProviderError, ProviderErrorCode
from world_engine.application.testimony_voice import rephrase_repaired_testimony


def _all_checks(**changes):
    checks = {
        "no_omission": True,
        "no_addition": True,
        "same_roles_and_timing": True,
        "same_scope_and_attribution": True,
        "same_uncertainty_and_stance": True,
        "quotes_preserved": True,
        "natural_voice": True,
        "ambiguous": False,
    }
    return checks | changes


class SequenceGenerator:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []

    async def __call__(self, system_prompt, payload, schema):
        self.calls.append((system_prompt, payload, schema))
        result = self.outputs.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


@pytest.mark.asyncio
async def test_approved_rewrite_uses_public_voice_and_independent_bidirectional_audit():
    approved = 'I checked the seal yesterday, but I am not certain whether the line was replaced.'
    reply = 'Yesterday I looked over the seal, though I cannot say for sure whether the line was replaced.'
    generator = SequenceGenerator({"reply": reply}, _all_checks())

    result = await rephrase_repaired_testimony(
        generator,
        approved,
        "Was the line replaced?",
        "Mara",
        "Measured, plain-spoken, and careful about uncertainty.",
    )

    assert result == reply
    assert len(generator.calls) == 2
    proposal_payload = generator.calls[0][1]
    audit_payload = generator.calls[1][1]
    assert proposal_payload["public_speech_style"].startswith("Measured")
    assert audit_payload["approved_answer"] == approved
    assert audit_payload["proposed_reply"] == reply
    assert "第一人称‘我’" in generator.calls[0][0]
    assert "第三人称" in generator.calls[0][0]
    assert "第一人称‘我’" in generator.calls[1][0]
    assert "第三人称" in generator.calls[1][0]
    assert "同一件事的不确定只表达一次" in generator.calls[0][0]
    assert "双向检查" in generator.calls[1][0]
    assert generator.calls[0][2]["additionalProperties"] is False
    assert generator.calls[1][2]["required"] == [
        "no_omission",
        "no_addition",
        "same_roles_and_timing",
        "same_scope_and_attribution",
        "same_uncertainty_and_stance",
        "quotes_preserved",
        "natural_voice",
        "ambiguous",
    ]


@pytest.mark.asyncio
async def test_empty_malformed_and_malicious_rewrites_fail_closed():
    approved = 'She said, “the east door was open,” though I do not know if that was true.'

    for invalid_proposal in ({"reply": "   "}, {"reply": "A reply", "extra": "unsupported"}):
        generator = SequenceGenerator(invalid_proposal)
        assert await rephrase_repaired_testimony(
            generator, approved, "What did she report?", "Mara"
        ) == approved
        assert len(generator.calls) == 1

    altered_quote = "She said, 'the east door was open,' though I do not know if that was true."
    generator = SequenceGenerator({"reply": altered_quote})
    assert await rephrase_repaired_testimony(
        generator, approved, "What did she report?", "Mara"
    ) == approved
    assert len(generator.calls) == 1

    malicious = 'She said, “the east door was open,” and I personally opened it yesterday and confirmed it was unlocked.'
    generator = SequenceGenerator(
        {"reply": malicious},
        _all_checks(no_addition=False, same_roles_and_timing=False, quotes_preserved=False),
    )
    assert await rephrase_repaired_testimony(
        generator, approved, "What did she report?", "Mara"
    ) == approved
    assert len(generator.calls) == 2


@pytest.mark.asyncio
async def test_uncertain_attendance_cannot_be_rephrased_as_a_definite_absence():
    approved = "I might have attended the meeting, but I cannot remember clearly."
    generator = SequenceGenerator(
        {"reply": "I was not at the meeting."},
        _all_checks(
            no_omission=False,
            no_addition=False,
            same_uncertainty_and_stance=False,
        ),
    )

    result = await rephrase_repaired_testimony(
        generator, approved, "Were you at the meeting?", "Mara"
    )

    assert result == approved


@pytest.mark.asyncio
async def test_soft_provider_failures_fall_back_but_other_errors_propagate():
    approved = "I am not sure what happened."
    for code in (ProviderErrorCode.INVALID_OUTPUT, ProviderErrorCode.TRUNCATED, ProviderErrorCode.TIMEOUT, ProviderErrorCode.UNAVAILABLE):
        generator = SequenceGenerator(ProviderError(code, "temporary failure"))
        assert await rephrase_repaired_testimony(
            generator, approved, "What happened?", "Mara"
        ) == approved

    for code in (ProviderErrorCode.CANCELLED, ProviderErrorCode.RATE_LIMITED):
        generator = SequenceGenerator(ProviderError(code, "provider error"))
        with pytest.raises(ProviderError):
            await rephrase_repaired_testimony(generator, approved, "What happened?", "Mara")

    generator = SequenceGenerator(RuntimeError("unexpected programming error"))
    with pytest.raises(RuntimeError, match="unexpected programming error"):
        await rephrase_repaired_testimony(generator, approved, "What happened?", "Mara")
