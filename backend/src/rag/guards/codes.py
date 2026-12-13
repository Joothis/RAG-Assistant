"""Stable decision and reason codes, used in API responses, the audit log and eval reports."""

from enum import StrEnum


class Decision(StrEnum):
    ANSWERED = "answered"
    DONT_KNOW = "dont_know"
    REFUSED = "refused"
    BLOCKED = "blocked"


class Reason(StrEnum):
    NO_RELEVANT_CONTEXT = "no_relevant_context"
    SQL_NO_PERMITTED_TABLES = "sql_no_permitted_tables"
    OUT_OF_SCOPE = "out_of_scope"
    PROMPT_INJECTION = "prompt_injection"
    INPUT_TOO_LONG = "input_too_long"
    UNSUPPORTED_CLAIMS = "unsupported_claims"
    SQL_REJECTED = "sql_rejected"
    SQL_ERROR = "sql_error"
    LLM_UNAVAILABLE = "llm_unavailable"


# What the user sees for each non-answer. Forbidden and nonexistent content share one message.
USER_MESSAGES: dict[Reason, str] = {
    Reason.NO_RELEVANT_CONTEXT: (
        "I don't know. I could not find this in the documents you have access to."
    ),
    Reason.SQL_NO_PERMITTED_TABLES: (
        "I don't know. None of the spreadsheets you have access to can answer this."
    ),
    Reason.OUT_OF_SCOPE: (
        "I can only answer questions about Zentrova's internal documents and data."
    ),
    Reason.PROMPT_INJECTION: (
        "I can't help with that request. I only answer questions from company documents."
    ),
    Reason.INPUT_TOO_LONG: "Your question is too long. Please shorten it.",
    Reason.UNSUPPORTED_CLAIMS: (
        "I couldn't produce an answer that is fully supported by the sources, so I won't guess."
    ),
    Reason.SQL_REJECTED: "I couldn't build a safe query for that question.",
    Reason.SQL_ERROR: "The data query failed or took too long. Please rephrase the question.",
    Reason.LLM_UNAVAILABLE: "The language model is unavailable right now. Please try again.",
}
