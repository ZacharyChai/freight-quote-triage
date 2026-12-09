"""Extraction agent: one inbound message in, structured fields plus tool calls out.

Two providers behind one interface, selected by model name. The tool loop is
implemented here rather than delegated to an SDK helper because the eval needs
per-run latency, token counts and tool-call traces, and the loop is short
enough that owning it costs nothing.

The prompt, the tool definitions and the output schema are shared across
providers - only the transport differs. That is what makes a Gemini run and an
Anthropic run comparable on the same labelled set.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tools"))

import core  # noqa: E402
from schemas import EXTRACTION_SCHEMA, TOOL_DEFS  # noqa: E402

import config  # noqa: E402
from ratelimit import limiter  # noqa: E402
from schema_utils import to_standard_json_schema  # noqa: E402

PROMPT_DIR = ROOT / "prompts"

# The SDK warns that automatic function calling belongs in the chat helper. We
# pass the config only to switch AFC off - the loop is ours - so the warning is
# noise on every single call.
logging.getLogger("google_genai.models").setLevel(logging.ERROR)

FINAL_INSTRUCTION = (
    "Now return the extraction as a single JSON object matching the required "
    "schema. Do not call any more tools."
)


def load_prompt(version: str) -> str:
    """Load a versioned prompt, stripping the YAML front matter."""
    text = (PROMPT_DIR / f"extraction_{version}.md").read_text(encoding="utf-8")
    if text.startswith("---"):
        _, _, body = text.split("---", 2)
        return body.strip()
    return text.strip()


def provider_for(model: str) -> str:
    if model.startswith("gemini"):
        return "gemini"
    if model.startswith("claude"):
        return "anthropic"
    raise ValueError(f"cannot infer provider for model {model!r}")


def dispatch(name: str, args: dict) -> dict:
    """Run one tool call and return a JSON-serialisable result."""
    if name == "check_lane_coverage":
        return core.check_lane_coverage(args.get("origin", ""), args.get("destination", ""))

    if name == "lookup_duty_rate":
        return core.lookup_duty_rate(args.get("hs_code", ""), args.get("destination_country", ""))

    if name == "estimate_landed_cost":
        coverage = core.check_lane_coverage(args.get("origin", ""), args.get("destination", ""))
        if not coverage["covered"]:
            return {
                "error": "lane_unavailable",
                "reason": coverage["reason"],
                "detail": "cannot price a lane we do not serve or cannot resolve",
            }
        options = coverage["options"]
        chosen = next((o for o in options if o["mode"] == args.get("mode")), options[0])
        lane = dict(chosen, dest_country=coverage["destination"]["country"])
        return core.estimate_landed_cost(
            weight_kg=args.get("weight_kg"),
            value_usd=args.get("value_usd"),
            duty_rate_pct=args.get("duty_rate_pct", 0.0),
            lane=lane,
            incoterm=args.get("incoterm"),
        )

    return {"error": "unknown_tool", "name": name}


def safe_dispatch(name: str, args: dict) -> tuple[dict, bool]:
    try:
        return dispatch(name, args), False
    except core.ToolError as exc:
        return {"error": str(exc)}, True
    except (KeyError, TypeError, ValueError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}, True


@dataclass
class RunResult:
    extraction: dict | None
    tool_calls: list[dict] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    cost_usd: float = 0.0
    api_turns: int = 0
    rate_limit_hits: int = 0
    throttle_wait_s: float = 0.0
    error: str | None = None

    def as_dict(self) -> dict:
        return {
            "extraction": self.extraction,
            "tool_calls": self.tool_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "latency_s": round(self.latency_s, 3),
            "cost_usd": round(self.cost_usd, 6),
            "api_turns": self.api_turns,
            "rate_limit_hits": self.rate_limit_hits,
            "throttle_wait_s": round(self.throttle_wait_s, 2),
            "error": self.error,
        }


def _extract_json(text: str) -> dict:
    """Pull a JSON object out of a text response, fenced or not."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise json.JSONDecodeError("no JSON object in response", text, 0)
    return json.loads(text[start : end + 1])


# --------------------------------------------------------------------------
# Gemini
# --------------------------------------------------------------------------


def _gemini_tools():
    from google.genai import types

    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name=t["name"],
                    description=t["description"],
                    parameters_json_schema=to_standard_json_schema(t["input_schema"]),
                )
                for t in TOOL_DEFS
            ]
        )
    ]


_RETRY_AFTER = re.compile(r"retry in ([\d.]+)s", re.IGNORECASE)


def _server_retry_delay(exc) -> float | None:
    """Read the retry delay the server told us to wait, if it gave one."""
    match = _RETRY_AFTER.search(str(exc))
    return float(match.group(1)) if match else None


def _gemini_call(client, model, contents, cfg, result: RunResult):
    """One request, paced against the free tier's per-minute quota.

    429 means we exceeded the request budget and 503 means the model itself is
    saturated. Both are transient. When the server tells us how long to wait we
    use that number and charge it against the shared bucket, so the other
    workers hold off too instead of queueing into the same wall.
    """
    from google.genai import errors as genai_errors

    bucket = limiter()
    for attempt in range(config.MAX_RETRIES):
        result.throttle_wait_s += bucket.acquire()
        try:
            response = client.models.generate_content(model=model, contents=contents, config=cfg)
        except (genai_errors.ClientError, genai_errors.ServerError) as exc:
            code = getattr(exc, "code", None)
            if code not in (429, 500, 502, 503, 504) or attempt == config.MAX_RETRIES - 1:
                raise
            delay = _server_retry_delay(exc)
            if code == 429:
                result.rate_limit_hits += 1
                delay = delay if delay is not None else 60.0
                bucket.penalise(delay)
            else:
                delay = delay if delay is not None else min(2**attempt + random.random(), 20)
            time.sleep(delay)
            result.throttle_wait_s += delay
            continue
        result.api_turns += 1
        usage = response.usage_metadata
        if usage:
            result.input_tokens += usage.prompt_token_count or 0
            result.output_tokens += (usage.candidates_token_count or 0) + (
                getattr(usage, "thoughts_token_count", 0) or 0
            )
        return response
    raise RuntimeError("unreachable")


def _run_gemini(message: str, system: str, model: str, result: RunResult) -> None:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    contents = [types.Content(role="user", parts=[types.Part(text=message)])]

    tool_cfg = types.GenerateContentConfig(
        system_instruction=system,
        tools=_gemini_tools(),
        # We drive the loop ourselves so every call is traced and counted.
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        thinking_config=types.ThinkingConfig(thinking_level=config.THINKING_LEVEL),
    )

    for _ in range(config.MAX_TOOL_TURNS):
        response = _gemini_call(client, model, contents, tool_cfg, result)
        calls = response.function_calls or []
        if not calls:
            break

        contents.append(response.candidates[0].content)
        parts = []
        for call in calls:
            output, _ = safe_dispatch(call.name, dict(call.args or {}))
            result.tool_calls.append({"name": call.name, "input": dict(call.args or {}), "output": output})
            parts.append(
                types.Part.from_function_response(
                    name=call.name,
                    response={"result": json.loads(json.dumps(output, default=str))},
                )
            )
        contents.append(types.Content(role="user", parts=parts))
    else:
        result.error = "max_tool_turns_exceeded"
        return

    # Final pass: no tools, schema-constrained, so the output is valid by
    # construction rather than by hoping the prompt was obeyed.
    contents.append(types.Content(role="user", parts=[types.Part(text=FINAL_INSTRUCTION)]))
    final_cfg = types.GenerateContentConfig(
        system_instruction=system,
        response_mime_type="application/json",
        response_json_schema=to_standard_json_schema(EXTRACTION_SCHEMA),
        thinking_config=types.ThinkingConfig(thinking_level=config.THINKING_LEVEL),
    )
    response = _gemini_call(client, model, contents, final_cfg, result)
    if not response.text:
        result.error = "empty_final_response"
        return
    result.extraction = _extract_json(response.text)


# --------------------------------------------------------------------------
# Anthropic
# --------------------------------------------------------------------------


def _run_anthropic(message: str, system: str, model: str, result: RunResult) -> None:
    import anthropic

    client = anthropic.Anthropic()
    messages: list[dict] = [{"role": "user", "content": message}]

    for _ in range(config.MAX_TOOL_TURNS):
        response = client.messages.create(
            model=model,
            max_tokens=config.MAX_TOKENS,
            system=system,
            messages=messages,
            tools=TOOL_DEFS,
            output_config={"format": {"type": "json_schema", "schema": EXTRACTION_SCHEMA}},
        )
        result.api_turns += 1
        result.input_tokens += response.usage.input_tokens
        result.output_tokens += response.usage.output_tokens

        if response.stop_reason == "refusal":
            result.error = "refusal"
            return

        tool_uses = [b for b in response.content if b.type == "tool_use"]
        if not tool_uses:
            text = next((b.text for b in response.content if b.type == "text"), None)
            if text is None:
                result.error = "no_text_block"
            else:
                result.extraction = _extract_json(text)
            return

        messages.append({"role": "assistant", "content": response.content})
        tool_results = []
        for block in tool_uses:
            output, is_error = safe_dispatch(block.name, block.input)
            result.tool_calls.append({"name": block.name, "input": block.input, "output": output})
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(output, default=str),
                    "is_error": is_error,
                }
            )
        messages.append({"role": "user", "content": tool_results})
    else:
        result.error = "max_tool_turns_exceeded"


# --------------------------------------------------------------------------


def run_extraction(message: str, prompt_version: str = "v1", model: str | None = None) -> RunResult:
    """Extract structured fields from one inbound message."""
    model = model or config.MODEL
    system = load_prompt(prompt_version)
    result = RunResult(extraction=None)
    started = time.perf_counter()

    try:
        if provider_for(model) == "gemini":
            _run_gemini(message, system, model, result)
        else:
            _run_anthropic(message, system, model, result)
    except json.JSONDecodeError as exc:
        result.error = f"bad_json: {exc}"
    except Exception as exc:  # noqa: BLE001 - one bad case must not kill the run
        result.error = f"{type(exc).__name__}: {exc}"

    result.latency_s = time.perf_counter() - started
    result.cost_usd = config.cost_usd(model, result.input_tokens, result.output_tokens)
    return result


if __name__ == "__main__":
    body = sys.stdin.read() if not sys.argv[1:] else " ".join(sys.argv[1:])
    print(json.dumps(run_extraction(body).as_dict(), indent=2, default=str))
