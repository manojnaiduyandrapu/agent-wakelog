"""Attribute names.

The gen_ai names follow the OpenTelemetry GenAI conventions, which are still in development:
https://github.com/open-telemetry/semantic-conventions-genai (read at commit 153147e).
They are written out here because the constants in the Python package are marked deprecated.
"""

OPERATION = "gen_ai.operation.name"
AGENT = "gen_ai.agent.name"
CONVERSATION = "gen_ai.conversation.id"
PROVIDER = "gen_ai.provider.name"
REQUEST_MODEL = "gen_ai.request.model"
RESPONSE_MODEL = "gen_ai.response.model"
FINISH_REASONS = "gen_ai.response.finish_reasons"
INPUT_TOKENS = "gen_ai.usage.input_tokens"  # includes the cached ones below
CACHE_READ_TOKENS = "gen_ai.usage.cache_read.input_tokens"
CACHE_WRITE_TOKENS = "gen_ai.usage.cache_write.input_tokens"
OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
TOOL = "gen_ai.tool.name"
ERROR_TYPE = "error.type"

# Things the conventions have no name for. A span with a trigger is one wake-up.
SUBJECT = "wakelog.subject"
TRIGGER = "wakelog.trigger"
HAPPENED_AT = "wakelog.happened_at"
ATTEMPT = "wakelog.attempt"
OUTCOME = "wakelog.outcome"
REASON = "wakelog.reason"
COST_USD = "wakelog.cost_usd"
WAITING_FOR = "wakelog.waiting_for"  # who has to act next, or "nothing"
VERDICT = "wakelog.verdict"  # what a person decided: approved or rejected
INPUT_HASH = "wakelog.input_hash"  # tells whether two calls were the same, not what they were

# Prompts, answers and tool data. Never kept unless someone asks for it.
CONTENT = frozenset(
    {
        "gen_ai.input.messages",
        "gen_ai.output.messages",
        "gen_ai.system_instructions",
        "gen_ai.tool.definitions",
        "gen_ai.tool.call.arguments",
        "gen_ai.tool.call.result",
        "gen_ai.retrieval.documents",
        "gen_ai.retrieval.query.text",
        "gen_ai.prompt",
        "gen_ai.completion",
        # Error messages often quote the input that caused them.
        "exception.message",
        "exception.stacktrace",
    }
)
