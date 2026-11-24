import pytest

from escalation_policy import evaluate_escalation


@pytest.mark.parametrize(
    "email,urgency,expected",
    [
        (
            "How do I reset my password?",
            "low",
            False,
        ),
        (
            "I was charged twice for my subscription.",
            "medium",
            False,
        ),
        (
            "Someone accessed my account without permission.",
            "medium",
            True,  # Current rules do not yet match this wording.
        ),
        (
            "There has been a security breach.",
            "high",
            True,
        ),
        (
            "Our entire service is down.",
            "high",
            True,
        ),
        (
            "I noticed a fraudulent transaction.",
            "medium",
            True,
        ),
    ],
)
def test_escalation_decision(email, urgency, expected):
    result = evaluate_escalation(email, urgency)

    assert result["requires_escalation"] is expected