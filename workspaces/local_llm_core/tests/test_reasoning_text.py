"""The reasoning of a model never ends up in its answer, whatever way the model writes it."""

from __future__ import annotations

import pytest

from workspaces.local_llm_core.routes.benchmark import _split_think_tags
from workspaces.local_llm_core.services.local_answer import answer_text, without_reasoning


@pytest.mark.parametrize(
    ("written", "answer"),
    [
        ("The answer.", "The answer."),
        ("<think>hmm</think>The answer.", "The answer."),
        ("<think>hmm", ""),
        ("\u2309\n</think>\n\nThe answer.", "The answer."),
        ("The answer.\n</think>\n\nThe answer.", "The answer."),
        ("<think>one</think>First. <think>two</think>Second.", "First. Second."),
        ("Use <b> and </b>.", "Use <b> and </b>."),
    ],
)
def test_reasoning_is_left_out(written: str, answer: str) -> None:
    assert without_reasoning(written) == answer
    assert answer_text({"choices": [{"message": {"content": written}}]}) == answer
    assert _split_think_tags(written)[1] == answer
