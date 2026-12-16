#!/usr/bin/env python3
"""
Shai interactive chat client.

Supports OpenRouter (free models), Gemini, Anthropic, OpenAI, and Kilo Gateway.
Uses the same shai_config.json and provider/model selection behaviour as agent.py.
Standard-library only.
"""

import ast
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from modules.empty_response_retry import request_with_empty_response_retries
from modules.project_paths import set_active_project_root, resolve_startup_project_root
from modules.project_state import ensure_project_state
from modules.terminal_style import colorize
from modules.commands.shai_command import resolve_shai_command
from modules.commands.registry import normalize_command
from modules.ui.spinner import Spinner
from modules.model_routing import (
    resolve_model as resolve_routed_model,
    resolve_model_candidates,
    request_with_model_fallback,
    is_model_unavailable_error,
)
from modules.provider_selection import (
    PROVIDERS, initialize_provider, get_provider_config,
    provider_api_key, build_provider_url, build_provider_headers,
    provider_timeout, get_available_models as shared_get_available_models,
)
from modules.logging_config import init_default_logging, get_logger, log_api_payload
from modules.reasoning_handlers import display_reasoning_summary
from modules.conversation_history import (
    ConversationHistory, input_with_history, input_without_history
)
from modules.agent_safeguards import compact_conversation_history
from modules.context_meter import (
    estimate_messages_tokens, get_context_window, format_context_status,
    history_char_budget, log_and_display_usage, resolve_context_limit,
    ollama_native_base_url
)
from modules.tools import (
    configure_root as configure_tools_root, safe_path, list_files, read_file,
    search_files, git_status, git_diff, get_file_outline, find_symbol,
    find_references, get_project_map, get_test_map, inspect_test_failure,
    TOOL_DISPATCH_READ_ONLY, FUNCTIONS_READ_ONLY,
)

SCRIPT_DIR = pathlib.Path(__file__).resolve().parents[2]
ROOT = resolve_startup_project_root()
set_active_project_root(ROOT)
configure_tools_root(ROOT)
ensure_project_state(ROOT)
CONFIG_FILE = SCRIPT_DIR / "assets" / "shai_config.json"
DEFAULT_API_TIMEOUT_SECONDS = 300

# Define the logger before loading configuration: API_TIMEOUT_SECONDS is
# initialized at import time and load_config() may need to report bad JSON.
LOGGER = get_logger("shai.chat")
_INACTIVE_MODEL_ROUTE = False


def _merge_config_section(base, extra):
    if not isinstance(base, dict) or not isinstance(extra, dict):
        return
    for k, v in extra.items():
        if k not in base:
            base[k] = v
        elif isinstance(base[k], dict) and isinstance(v, dict):
            _merge_config_section(base[k], v)


def load_config():
    try:
        with CONFIG_FILE.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
        if not isinstance(value, dict):
            return {}
        for filename in (
            "provider_config.json", "command_config.json",
            "cli_config.json", "logging_config.json",
        ):
            try:
                with (CONFIG_FILE.parent / filename).open("r", encoding="utf-8") as extra:
                    section = json.load(extra)
                if isinstance(section, dict):
                    _merge_config_section(value, section)
            except (FileNotFoundError, OSError, ValueError, TypeError):
                pass
        from modules.project_state import migrate_legacy_model_selection
        from modules.model_routing import load_default_model
        migrate_legacy_model_selection(ROOT, CONFIG_FILE)
        selection = load_default_model(ROOT)
        value.update(selection)
        state_dir = ROOT / ".shai"
        try:
            model_data = json.loads((state_dir / "model_config.json").read_text(encoding="utf-8"))
            if isinstance(model_data, dict):
                value.setdefault("model_config", {})
                _merge_config_section(value["model_config"], model_data)
        except (OSError, ValueError, TypeError):
            pass
        return value
    except (OSError, ValueError, TypeError):
        LOGGER.exception("Could not load Shai configuration; using defaults")
        return {}

def load_api_timeout_seconds():
    value = load_config().get("api_timeout_seconds", DEFAULT_API_TIMEOUT_SECONDS)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        LOGGER.warning("Invalid api_timeout_seconds=%r; using %s seconds.",
                       value, DEFAULT_API_TIMEOUT_SECONDS)
        return DEFAULT_API_TIMEOUT_SECONDS
    return value


API_TIMEOUT_SECONDS = load_api_timeout_seconds()

MAX_FILE_SIZE = 200_000




# Tool dispatch for read-only tools


SYSTEM_PROMPT = (
    "You are Shai, a helpful AI assistant. Be accurate, concise, and "
    "honest. If you are unsure, say so. You are in chat mode and have "
    "access to read-only tools to inspect the local project."
)




def extract_anthropic_response(response):
    """Return (text, tool-use blocks) from an Anthropic response."""
    text_parts = []
    tool_uses = []

    for block in response.get("content", []):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            value = block.get("text", "")
            if value:
                text_parts.append(value)
        elif block.get("type") == "tool_use":
            tool_uses.append(block)

    return "\n".join(text_parts), tool_uses


def request_json(url, key, provider, body=None):
    config = get_provider_config(provider)
    if config.get("auth_type") == "query" and key:
        separator = "&" if "?" in url else "?"
        url += separator + urllib.parse.urlencode({
            config.get("auth_query_param", "key"): key
        })
    headers = build_provider_headers(provider, key)

    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(
        url, data=data, headers=headers,
        method="POST" if data is not None else "GET"
    )

    payload_bytes = len(data) if data is not None else 0
    if body is not None:
        log_api_payload(LOGGER, "API REQUEST", body)
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=provider_timeout(provider, API_TIMEOUT_SECONDS)) as response:
            raw = response.read().decode("utf-8")
            parsed_response = json.loads(raw)
            log_api_payload(LOGGER, "API RESPONSE", parsed_response)
            return parsed_response
    except (TimeoutError, socket.timeout):
        LOGGER.exception("HTTP request timed out provider=%s after %ss",
                         provider, API_TIMEOUT_SECONDS)
        raise
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        log_api_payload(LOGGER, "API ERROR RESPONSE", detail)
        if _INACTIVE_MODEL_ROUTE and is_model_unavailable_error(detail):
            pass
        else:
            LOGGER.warning("HTTP API error provider=%s status=%s body=%s",
                           provider, error.code, detail[:1000])
        raise RuntimeError(
            "API error {}: {}".format(error.code, detail[:2000])
        )
    except urllib.error.URLError as error:
        LOGGER.exception("Network error provider=%s", provider)
        raise RuntimeError("Network error: " + str(error))


def get_available_models(provider):
    """Use the shared provider registry/configuration for model discovery."""
    return shared_get_available_models(provider)


def choose_model(models, preferred=None):
    if not models:
        raise RuntimeError("No models are currently available.")

    print("\nAvailable models:\n")
    for number, model in enumerate(models, 1):
        marker = " [saved]" if model == preferred else ""
        print("{:3}. {}{}".format(number, model, marker))

    if preferred in models:
        default_number = models.index(preferred) + 1
        prompt = "\nChoose model [{}] (Enter keeps saved model): ".format(
            default_number
        )
    else:
        default_number = None
        prompt = "\nChoose model number: "

    while True:
        choice = input_without_history(prompt).strip()
        if not choice and default_number is not None:
            return models[default_number - 1]
        try:
            index = int(choice) - 1
            if 0 <= index < len(models):
                return models[index]
        except ValueError:
            pass
        print("Invalid selection. Enter a number from the list.")


def _ollama_native_to_openai(parsed):
    """Normalize a native /api/chat response to the choices shape."""
    native_message = parsed.get("message") or {}
    tool_calls = []
    for call in native_message.get("tool_calls") or []:
        fn = call.get("function") or {}
        arguments = fn.get("arguments")
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments or {})
        tool_calls.append({
            "id": call.get("id") or "",
            "type": "function",
            "function": {"name": fn.get("name", ""), "arguments": arguments},
        })
    message = {"role": "assistant", "content": native_message.get("content") or ""}
    if tool_calls:
        message["tool_calls"] = tool_calls
    prompt_tokens = parsed.get("prompt_eval_count") or 0
    completion_tokens = parsed.get("eval_count") or 0
    return {
        "choices": [{
            "message": message,
            "finish_reason": "tool_calls" if tool_calls else "stop",
        }],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _sanitize_ollama_history(history):
    """Return history formatted for Ollama's native ``/api/chat`` endpoint.

    Ollama's native ``/api/chat`` expects ``content`` to be a string and
    ``tool_calls[].function.arguments`` to be a JSON object (``dict``), NOT a
    JSON-encoded string. Sending a string for ``arguments`` causes Ollama to
    fail with ``"Value looks like object, but can't find closing '}' symbol"``.
    The caller's in-memory history is not mutated.
    """
    sanitized = []
    for item in history:
        if not isinstance(item, dict):
            continue
        message = dict(item)

        # Coerce content to string
        content = message.get("content", "")
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text", "")
                    if text:
                        parts.append(text)
            content = "\n".join(parts)
        elif content is None:
            content = ""
        elif not isinstance(content, str):
            content = str(content)
        message["content"] = content

        # Coerce tool_calls arguments to dict (object) and id/type to strings
        tool_calls = message.get("tool_calls")
        if tool_calls == []:
            message.pop("tool_calls", None)
        elif isinstance(tool_calls, list):
            clean_calls = []
            for call in tool_calls:
                if not isinstance(call, dict):
                    continue
                clean_call = dict(call)
                fn = clean_call.get("function")
                if isinstance(fn, dict):
                    fn = dict(fn)
                    args = fn.get("arguments")
                    if isinstance(args, dict):
                        fn["arguments"] = dict(args)
                    elif isinstance(args, str):
                        try:
                            parsed_args = json.loads(args) if args.strip() else {}
                            fn["arguments"] = parsed_args if isinstance(parsed_args, dict) else {}
                        except (ValueError, TypeError):
                            fn["arguments"] = {}
                    else:
                        fn["arguments"] = {}
                    clean_call["function"] = fn
                call_id = clean_call.get("id")
                if call_id is not None and not isinstance(call_id, str):
                    clean_call["id"] = str(call_id)
                call_type = clean_call.get("type")
                if call_type is not None and not isinstance(call_type, str):
                    clean_call["type"] = str(call_type)
                clean_calls.append(clean_call)
            message["tool_calls"] = clean_calls

        # Coerce tool_call_id to string (tool result messages)
        tool_call_id = message.get("tool_call_id")
        if tool_call_id is not None and not isinstance(tool_call_id, str):
            message["tool_call_id"] = str(tool_call_id)

        sanitized.append(message)
    return sanitized


def api_request(history, provider, model, task_role="chat"):
    global _INACTIVE_MODEL_ROUTE
    previous_inactive_route = _INACTIVE_MODEL_ROUTE
    routes = resolve_model_candidates(task_role, ROOT, provider, model)

    def request_for_route(route):
        global _INACTIVE_MODEL_ROUTE
        _INACTIVE_MODEL_ROUTE = bool(route["routed"])
        selected_provider, selected_model = route["provider"], route["model"]
        LOGGER.info("Chat model role=%s provider=%s model=%s routed=%s reason=%s",
                    task_role, selected_provider, selected_model,
                    route["routed"], route["reason"])
        key = provider_api_key(selected_provider)
        supports_tools = get_provider_config(selected_provider)["format"] in ("openai", "anthropic")

        if get_provider_config(selected_provider)["format"] == "anthropic":
            messages = [item for item in history if item.get("role") != "system"]
            body = {
                "model": selected_model,
                "max_tokens": 8192,
                "system": SYSTEM_PROMPT,
                "messages": messages,
            }
            if supports_tools:
                body["tools"] = FUNCTIONS_READ_ONLY
        elif selected_provider == "ollama":
            # Native endpoint: the OpenAI-compatible endpoint ignores
            # num_ctx, so local models stay stuck at Ollama's 4096-token
            # default and long prompts fail with HTTP 400.
            base_url = get_provider_config(selected_provider).get("base_url")
            num_ctx = int(resolve_context_limit(
                selected_provider, selected_model, load_config(),
                ollama_native_base_url(base_url),
            ))
            body = {
                "model": selected_model,
                "messages": _sanitize_ollama_history(history),
                "stream": False,
                "options": {
                    "temperature": 0.2,
                    "num_ctx": num_ctx,
                    "num_predict": min(8192, num_ctx),
                },
            }
            if supports_tools:
                body["tools"] = FUNCTIONS_READ_ONLY
            parsed = request_json(
                ollama_native_base_url(base_url) + "/api/chat", key,
                selected_provider, body,
            )
            return _ollama_native_to_openai(parsed)
        else:
            body = {"model": selected_model, "messages": history}
            if selected_provider == "openai":
                body["max_completion_tokens"] = 8192
            else:
                body["temperature"] = 0.2
                body["max_tokens"] = 8192
            if supports_tools:
                body["tools"] = FUNCTIONS_READ_ONLY

        return request_json(
            build_provider_url(selected_provider, "chat"), key,
            selected_provider, body
        )

    try:
        return request_with_model_fallback(routes, request_for_route)
    finally:
        _INACTIVE_MODEL_ROUTE = previous_inactive_route


def response_text(response, provider):
    if get_provider_config(provider)["format"] == "anthropic":
        text, tool_uses = extract_anthropic_response(response)
        if tool_uses:
            # Convert Anthropic tool_uses to OpenAI-compatible format
            tool_calls = []
            for tu in tool_uses:
                tool_calls.append({
                    "id": tu.get("id", "call_" + str(hash(str(tu)))),
                    "type": "function",
                    "function": {
                        "name": tu.get("name"),
                        "arguments": json.dumps(tu.get("input", {}))
                    }
                })
            return text, tool_calls
        return text, []

    choices = response.get("choices", [])
    if not choices:
        raise RuntimeError("API returned no response choices.")

    message = choices[0].get("message", {})
    content = message.get("content", "")
    tool_calls = message.get("tool_calls", [])

    if isinstance(content, str):
        return content, tool_calls

    # Some OpenAI-compatible providers return an array of text blocks.
    if isinstance(content, list):
        pieces = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                pieces.append(block.get("text", ""))
        return "\n".join(piece for piece in pieces if piece), tool_calls

    return str(content) if content else "", tool_calls


def history_for_new_provider(history):
    """Retain plain-text conversation context across provider changes."""
    cleaned = []
    for item in history:
        role = item.get("role")
        if role == "system":
            cleaned.append(item)
        elif role in ("user", "assistant"):
            content = item.get("content")
            if isinstance(content, list):
                text_parts = [
                    block.get("text", "") for block in content
                    if isinstance(block, dict) and block.get("type") == "text"
                ]
                content = "\n".join(part for part in text_parts if part)
            if content:
                cleaned.append({"role": role, "content": content})
    if not cleaned or cleaned[0].get("role") != "system":
        cleaned.insert(0, {"role": "system", "content": SYSTEM_PROMPT})
    return cleaned



def _request_with_empty_response_retries(history, provider, model):
    retry_settings = load_config().get("retry", {})
    if not isinstance(retry_settings, dict):
        retry_settings = {}
    return request_with_empty_response_retries(
        lambda request_history: api_request(request_history, provider, model),
        history,
        get_provider_config(provider)["format"],
        retry_settings,
        LOGGER,
    )

def main():
    init_default_logging(load_config())
    LOGGER.info("Starting Shai chat api_timeout=%ss", API_TIMEOUT_SECONDS)
    try:
        provider, model = initialize_provider(auto_select=True)
    except (KeyboardInterrupt, EOFError):
        print("\nSetup cancelled.")
        return
    except Exception as error:
        print("\nStartup error:", error)
        return

    LOGGER.info("Selected provider=%s model=%s", provider, model)
    history_store = ConversationHistory(pathlib.Path.cwd(), "chat", SYSTEM_PROMPT)
    history = history_store.load()
    previous_provider = history_store.metadata().get("provider")
    if previous_provider and previous_provider != provider:
        history = history_for_new_provider(history)
        print("[Shai] Previous provider changed; retained text history.")
    history_store.save(history, provider=provider, model=model)

    print("\n" + colorize("Shai - Chat", "heading"))
    print("Provider:", provider)
    print("Model:", model)
    print("Commands: /help /model /project /status /reset /exit")

    while True:
        try:
            user_text = input_with_history("\n" + colorize("You: ", "user"), history_store).strip()
        except (KeyboardInterrupt, EOFError):
            print("\nGoodbye.")
            break

        if not user_text:
            continue
        natural_command = resolve_shai_command(user_text, "chat")
        if natural_command:
            print("[Shai] Interpreted as {}.".format(natural_command))
            user_text = natural_command
        user_text = normalize_command(user_text)
        if user_text == "/exit":
            print("Goodbye.")
            break
        if user_text in ("/model", "/switch", "/switch-model"):
            old_provider, old_model = provider, model
            try:
                provider, model = initialize_provider()
                LOGGER.info("Provider/model switched provider=%s model=%s",
                            provider, model)
            except (KeyboardInterrupt, EOFError):
                provider, model = old_provider, old_model
                print("\nModel switch cancelled; keeping {} / {}.".format(
                    provider, model
                ))
                continue
            except Exception as error:
                provider, model = old_provider, old_model
                print("\nCould not switch model: {}".format(error))
                continue
            history = history_for_new_provider(history)
            history_store.save(history, provider=provider, model=model)
            print("\nSwitched to: {} / {}".format(provider, model))
            continue
        if user_text == "/help":
            print(
                "\nChat with Shai normally.\n"
                "/model   - Switch provider and model\n"
                "/project - Switch project folder\n"
                "/reset   - Clear conversation history\n"
                "/status  - Show provider and model\n"
                "/exit    - Exit Shai"
            )
            continue
        if user_text == "/status":
            print("Provider:", provider)
            print("Model:", model)
            continue
        if user_text == "/reset":
            LOGGER.info("Conversation history reset")
            history = [{"role": "system", "content": SYSTEM_PROMPT}]
            history_store.clear()
            print("Conversation history cleared.")
            continue

        if user_text.startswith("/project "):
            new_path = user_text[len("/project "):].strip()
            if not new_path:
                print("Usage: /project <path>")
                continue
            try:
                new_root = pathlib.Path(new_path).expanduser().resolve()
                if not new_root.is_dir():
                    print("Error: '{}' is not a directory.".format(new_path))
                    continue
            except Exception as error:
                print("Error: Invalid path '{}': {}".format(new_path, error))
                continue
            global ROOT
            ROOT = new_root
            set_active_project_root(ROOT)
            configure_tools_root(ROOT)
            ensure_project_state(ROOT)
            from modules.logging_config import reset_default_logging
            reset_default_logging(load_config())
            history_store = ConversationHistory(ROOT, "chat", SYSTEM_PROMPT)
            history = history_store.load()
            history_store.save(history, provider=provider, model=model)
            print("Project switched to: {}".format(ROOT))
            continue

        history.append({"role": "user", "content": user_text})
        safeguards = load_config().get("agent_safeguards", {})
        if safeguards.get("enabled", True) is not False:
            def history_limit(key, default):
                value = safeguards.get(key, default)
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    return default
                return value
            history = compact_conversation_history(
                history,
                max_chars=history_char_budget(resolve_context_limit(provider, model, load_config()), history_limit("max_history_chars", 90000)),
                max_tool_result_chars=history_limit("max_tool_result_chars", 8000),
                keep_recent_turns=history_limit("keep_recent_turns", 4),
                max_recent_tool_cycles=history_limit("max_recent_tool_cycles", 6)
            )
        history_store.save(history, provider=provider, model=model)
        route = resolve_routed_model("chat", ROOT, provider, model)
        effective_provider, effective_model = route["provider"], route["model"]
        context_limit = get_context_window(effective_provider, effective_model, load_config())
        estimated_prompt_tokens = estimate_messages_tokens(history)
        context_status = format_context_status(
            estimated_prompt_tokens, context_limit
        )
        print("\n[Shai] {}".format(context_status))
        spinner = Spinner("Shai is thinking | " + context_status)
        spinner.start()
        LOGGER.info("Chat turn started provider=%s model=%s user_chars=%d history_messages=%d",
                    provider, model, len(user_text), len(history))
        try:
            response = _request_with_empty_response_retries(history, provider, model)
            log_and_display_usage(
                LOGGER, response, get_provider_config(provider)["format"],
                estimated_prompt_tokens, context_limit
            )
            display_reasoning_summary(provider, response)
            answer, tool_calls = response_text(response, provider)
        except Exception as error:
            LOGGER.exception("Chat turn failed provider=%s model=%s", provider, model)
            answer = None
            tool_calls = []
            print("\n" + colorize("Error:", "error"), error)
        finally:
            spinner.stop()

        # Handle tool calls if any
        if tool_calls:
            # Add assistant message with tool calls to history
            if get_provider_config(provider)["format"] == "anthropic":
                # For Anthropic, we need to format differently
                content = []
                if answer:
                    content.append({"type": "text", "text": answer})
                for tc in tool_calls:
                    content.append({
                        "type": "tool_use",
                        "id": tc["id"],
                        "name": tc["function"]["name"],
                        "input": json.loads(tc["function"]["arguments"])
                    })
                history.append({"role": "assistant", "content": content})
            else:
                # OpenAI-compatible format
                message = {"role": "assistant", "content": answer or ""}
                if tool_calls:
                    message["tool_calls"] = tool_calls
                history.append(message)
            history_store.save(history, provider=provider, model=model)

            # Execute tool calls
            tool_results = []
            for tc in tool_calls:
                call_id = tc["id"]
                function_data = tc["function"]
                name = function_data.get("name")
                raw_args = function_data.get("arguments", "{}")

                try:
                    args = json.loads(raw_args)
                    if not isinstance(args, dict):
                        raise ValueError("Tool arguments must be an object.")
                except (json.JSONDecodeError, ValueError) as e:
                    result = {"error": "Invalid tool arguments: " + str(e)}
                else:
                    if name in TOOL_DISPATCH_READ_ONLY:
                        try:
                            result = TOOL_DISPATCH_READ_ONLY[name](**args)
                        except Exception as e:
                            result = {"error": str(e)}
                    else:
                        result = {"error": "Unknown tool: " + name}

                # Format tool result
                if isinstance(result, dict) and "error" in result:
                    tool_content = "Error: " + result["error"]
                else:
                    tool_content = str(result)

                tool_results.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": tool_content
                })

            # Add tool results to history
            history.extend(tool_results)
            history_store.save(history, provider=provider, model=model)

            # Continue the conversation to get the final answer
            # Make another API call with the tool results
            spinner = Spinner("Shai is thinking | " + context_status)
            spinner.start()
            try:
                response = _request_with_empty_response_retries(history, provider, model)
                log_and_display_usage(
                    LOGGER, response, get_provider_config(provider)["format"],
                    estimated_prompt_tokens, context_limit
                )
                display_reasoning_summary(provider, response)
                answer, tool_calls = response_text(response, provider)
            except Exception as error:
                LOGGER.exception("Chat turn failed provider=%s model=%s", provider, model)
                answer = None
                print("\n" + colorize("Error:", "error"), error)
            finally:
                spinner.stop()

        if answer:
            LOGGER.info("Chat turn completed answer_chars=%d", len(answer))
            print("\n" + colorize(answer, "assistant"))
            if get_provider_config(provider)["format"] == "anthropic":
                history.append({
                    "role": "assistant",
                    "content": [{"type": "text", "text": answer}],
                })
            else:
                history.append({"role": "assistant", "content": answer})
            history_store.save(history, provider=provider, model=model)
        elif answer == "":
            print("\n" + colorize("No text response returned.", "warning"))
            history.pop()
            history_store.save(history, provider=provider, model=model)
        else:
            # Remove the failed user turn so it doesn't poison future context.
            history.pop()
            history_store.save(history, provider=provider, model=model)


if __name__ == "__main__":
    main()
