"""Approximate prompt/context usage and normalize provider token usage.

The pre-request estimate is deliberately labelled approximate. Exact token
usage is taken from provider response metadata whenever it is supplied.
"""
import json
import math
import urllib.error
import urllib.request


def estimate_text_tokens(text):
    """Conservative, dependency-free estimate (roughly four UTF-8 chars/token)."""
    if not text:
        return 0
    encoded_length = len(str(text).encode("utf-8"))
    return max(1, int(math.ceil(encoded_length / 4.0)))


def estimate_messages_tokens(messages, tools=None, system_text=None):
    payload = {"messages": messages or []}
    if tools:
        payload["tools"] = tools
    if system_text:
        payload["system"] = system_text
    serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # Add a small per-message framing allowance; tool schemas are included.
    count = estimate_text_tokens(serialized)
    count += 8 * len(messages or [])
    return count


def get_context_window(provider, model, config=None):
    """Resolve context capacity from model metadata and user overrides."""
    from modules.model_config import get_model_config, load_model_config

    source = config if isinstance(config, dict) else {}
    model_config = source.get("model_config")
    if not isinstance(model_config, dict):
        # Accept the new model-config object directly.
        model_config = source if any(k in source for k in ("models", "overrides", "defaults")) else None
    if model_config is None:
        model_config = load_model_config()
    value = get_model_config(provider, model, model_config).get("context_window")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value

    # Compatibility with callers passing the old flattened merged config.
    key = "{}::{}".format(provider, model)
    for section in ("model_context_window_overrides", "model_context_windows"):
        mapping = source.get(section, {})
        value = mapping.get(key) if isinstance(mapping, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


# ---------------------------------------------------------------------------
# Local Ollama context resolution
#
# Ollama loads models with a small default context (num_ctx=4096) regardless
# of the model's native maximum (e.g. qwen3.5:4b advertises 262144), and its
# OpenAI-compatible endpoint ignores num_ctx entirely - prompts then fail
# with HTTP 400 "the prompt is longer than the context length...". The
# native /api/chat endpoint honors options.num_ctx, so the engine sends
# Ollama requests there (see modules/engine/provider_api.py) with a num_ctx
# resolved as: explicit user config > model maximum from /api/show (capped)
# > Ollama's 4096 default.
# ---------------------------------------------------------------------------

OLLAMA_DEFAULT_NUM_CTX = 4096
OLLAMA_DEFAULT_NUM_CTX_CAP = 32768
_OLLAMA_CONTEXT_CACHE: dict = {}


def ollama_native_base_url(base_url=None) -> str:
    base = str(base_url or "http://127.0.0.1:11434/v1").rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")].rstrip("/")
    return base


def fetch_ollama_context_length(model, base_url=None, timeout=5):
    """Return the model's native context length from ``/api/show`` (cached)."""
    if not model:
        return None
    base = ollama_native_base_url(base_url)
    cache_key = (base, model)
    if cache_key in _OLLAMA_CONTEXT_CACHE:
        return _OLLAMA_CONTEXT_CACHE[cache_key]
    fetched = None
    try:
        request = urllib.request.Request(
            base + "/api/show",
            data=json.dumps({"model": model}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            info = json.loads(response.read().decode("utf-8"))
        for key, value in (info.get("model_info") or {}).items():
            if key.endswith("context_length") and isinstance(value, int) and value > 0:
                fetched = value
                break
    except Exception:
        fetched = None
    _OLLAMA_CONTEXT_CACHE[cache_key] = fetched
    return fetched


def resolve_context_limit(provider, model, config=None, ollama_base_url=None):
    """Effective context limit for prompt budgeting (and Ollama num_ctx).

    User-configured limits win. For Ollama without one, fall back to the
    model's native maximum capped at 32768 (allocating a 262k KV cache by
    default would exhaust memory), else Ollama's 4096 default. Other
    providers return their configured limit or ``None`` when unknown.
    """
    configured = get_context_window(provider, model, config)
    if configured:
        return configured
    if provider != "ollama":
        return None
    fetched = fetch_ollama_context_length(model, ollama_base_url)
    if fetched:
        return max(1024, min(int(fetched), OLLAMA_DEFAULT_NUM_CTX_CAP))
    return OLLAMA_DEFAULT_NUM_CTX


def prompt_token_budget(context_limit, reserve_output_tokens=None):
    """Tokens available for the prompt inside ``context_limit``."""
    if not context_limit:
        return None
    if reserve_output_tokens is None:
        reserve_output_tokens = min(4096, max(512, int(context_limit) // 4))
    return max(256, int(context_limit) - int(reserve_output_tokens))


def history_char_budget(context_limit, safeguards_max_chars):
    """Char budget for history compaction derived from a token limit.

    The estimator counts ~4 UTF-8 bytes per token, so bytes >= chars;
    3.2 chars/token keeps the estimate inside the token budget even for
    multibyte text while staying close for ASCII code/conversation.
    """
    safeguards_max_chars = int(safeguards_max_chars)
    budget_tokens = prompt_token_budget(context_limit)
    if budget_tokens is None:
        return safeguards_max_chars
    return min(safeguards_max_chars, int(budget_tokens * 3.2))


_CONTEXT_OVERFLOW_MARKERS = (
    "context length",
    "context_length",
    "context window",
    "prompt is longer",
    "prompt is too long",
    "maximum context",
    "too many tokens",
    "exceeds the maximum",
    "input length exceeds",
    "max_model_len",
    "context_length_exceeded",
)


def is_context_overflow_error(error) -> bool:
    """True when a provider error says the prompt exceeds the context."""
    text = str(error or "").lower()
    return any(marker in text for marker in _CONTEXT_OVERFLOW_MARKERS)


def extract_usage(response, provider_format=None):
    """Normalize OpenAI-compatible and Anthropic usage structures."""
    if not isinstance(response, dict):
        return {}
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return {}

    if provider_format == "anthropic" or "input_tokens" in usage:
        prompt = usage.get("input_tokens")
        completion = usage.get("output_tokens")
        total = usage.get("total_tokens")
    else:
        prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
        completion = usage.get("completion_tokens", usage.get("output_tokens"))
        total = usage.get("total_tokens")

    result = {}
    for key, value in (("prompt_tokens", prompt),
                       ("completion_tokens", completion),
                       ("total_tokens", total)):
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            result[key] = value
    if "total_tokens" not in result and (
        "prompt_tokens" in result or "completion_tokens" in result
    ):
        result["total_tokens"] = (
            result.get("prompt_tokens", 0) +
            result.get("completion_tokens", 0)
        )
    return result


def format_context_status(estimated_prompt_tokens, context_limit=None,
                          generated_tokens=None, exact=False):
    """Format a concise status line for the terminal spinner and prompt."""
    label = "Prompt" if exact else "Prompt estimate"
    if generated_tokens is not None:
        used = max(0, estimated_prompt_tokens) + max(0, generated_tokens)
        label = "Context used"
    else:
        used = max(0, estimated_prompt_tokens)

    if context_limit:
        percentage = min(999.0, (used / float(context_limit)) * 100.0)
        return "{}: {:,} / {:,} tokens ({:.1f}%)".format(
            label, used, context_limit, percentage
        )
    return "{}: ~{:,} tokens (context limit unknown)".format(label, used)


def log_and_display_usage(logger, response, provider_format, estimated_prompt,
                          context_limit, prefix="[Shai]"):
    """Print exact usage when present and log estimate/actual provider usage."""
    usage = extract_usage(response, provider_format)
    if not usage:
        logger.debug(
            "Token usage unavailable; estimated_prompt_tokens=%d context_limit=%s",
            estimated_prompt, context_limit
        )
        status = format_context_status(estimated_prompt, context_limit)
        try:
            from modules.live_status import STATUS
            STATUS.set_context(status)
        except Exception:
            print("{} {}".format(prefix, status))
        return usage

    prompt = usage.get("prompt_tokens", estimated_prompt)
    completion = usage.get("completion_tokens", 0)
    total = usage.get("total_tokens", prompt + completion)
    line = format_context_status(
        prompt, context_limit, generated_tokens=completion, exact=True
    )
    try:
        from modules.live_status import STATUS
        STATUS.set_context(line + " | prompt {:,} + generated {:,} = {:,}".format(
            prompt, completion, total
        ))
    except Exception:
        print("{} {} | prompt {:,} + generated {:,} = {:,} tokens".format(
            prefix, line, prompt, completion, total
        ))
    logger.debug(
        "Token usage exact_prompt=%s completion=%s total=%s estimated_prompt=%d context_limit=%s",
        prompt, completion, total, estimated_prompt, context_limit
    )
    return usage
