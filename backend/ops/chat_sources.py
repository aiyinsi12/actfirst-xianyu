"""Classify unbound chat history using visible business turns."""

from typing import Literal


DataSource = Literal["ops", "tainan_1999"]
PUBLIC = "tainan_1999"
OPS = "ops"
SOCIAL_INTENTS = {
    "greeting", "thanks", "assistant_identity", "assistant_help", "user_identity",
    "dispatch_help", "general_answer", "current_time", "business_time", "calendar",
}


def legacy_turn_source(public, intent, has_business):
    if public or intent == "public_dispatch":
        return PUBLIC
    if has_business or (intent and intent not in SOCIAL_INTENTS):
        return OPS
    return None
