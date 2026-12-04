
from domain_policy import is_clearly_out_of_scope
from outage_policy import detect_critical_outage


def apply_category_policy(email: str, predicted_category: str) -> str:
    """Apply transparent rules to clear account, outage, technical, and out-of-scope tickets."""

    text = email.lower().strip()

    # Clearly unrelated general knowledge / programming tutorial inquiries belong in 'other'
    if is_clearly_out_of_scope(email):
        return "other"

    # Clear account security, takeover and access signals
    account_signals = [
        "account takeover",
        "account was hacked",
        "account got hacked",
        "account has been hacked",
        "hacked my account",
        "hacked account",
        "compromised account",
        "compromised credentials",
        "compromised my credentials",
        "credentials compromised",
        "compromised",
        "unauthorized access",
        "someone accessed my account",
        "someone logged into my account",
        "logged into my profile",
        "logged into my account",
        "locked out of my account",
        "locked out",
        "account is locked",
        "reset password",
        "reset my password",
        "change my password",
        "recovery email",
        "recovery email changed",
    ]

    if any(signal in text for signal in account_signals):
        return "account"

    # Active critical service/production outages belong in technical
    if detect_critical_outage(email)["is_critical_outage"]:
        return "technical"

    # Clear technical failure signals
    technical_signals = [
        "keeps failing",
        "freezes",
        "crashes",
        "error message",
        "not working",
        "is broken",
        "failed to generate",
        "unable to generate",
        "doesn't work",
        "does not work",
    ]

    if any(signal in text for signal in technical_signals):
        return "technical"

    # General appreciation or feedback
    feedback_signals = [
        "thank you for your help",
        "thanks for your help",
        "everything works perfectly",
        "the issue is resolved",
        "great support",
        "excellent service",
        "patient and helpful",
        "very helpful",
    ]

    has_feedback = any(
        phrase in text for phrase in feedback_signals
    )

    # Avoid overriding feedback that mentions a specific support issue.
    specific_issue_signals = [
        "charged", "payment", "invoice", "refund",
        "crash", "error", "broken", "login",
        "log in", "password", "account locked",
        "subscription",
    ]

    has_specific_issue = any(
        signal in text for signal in specific_issue_signals
    )

    if has_feedback and not has_specific_issue:
        return "other"

    return predicted_category
