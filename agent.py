"""Extraction agent: one inbound message in, structured fields plus tool calls out.

A manual tool-calling loop rather than the SDK tool runner, because the eval
needs per-run latency, token counts and cost, and the loop is short enough that
owning it costs nothing.
"""

from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import anthropic

sys.path.insert(0, str(Path(__file__).parent / "tools"))
import core  # noqa: E402
from schemas import EXTRACTION_SCHEMA, TOOL_DEFS  # noqa: E402

import config  # noqa: E402

PROMPT_DIR = Path(__file__).parent / "prompts"


def load_prompt(version: str) -> str:
    """Load a versioned prompt, stripping the YAML front matter."""
    text = (PROMPT_DIR / f"extraction_{version}.md").read_text(encoding="utf-8")
    if text.startswith("---"):
        _, _, body = text.split("---", 2)
        return body.strip()
    return text.strip()


def dispatch(name: str, args: dict) -> dict:
    """Run one tool call and return a JSON-serialisable result."""
    if name == "check_lane_coverage":
        return core.check_lane_coverage(args["origin"], args["destination"])

    if name == "lookup_duty_rate":
        return core.lookup_duty_rate(args["hs_code"], args["destination_country"])

    if name == "estimate_landed_cost":
        coverage = core.check_lane_coverage(args["origin"], args["destination"])
        if not coverage["covered"]:
            return {
                "error": "lane_unavailable",
                "reason": coverage["reason"],
                "detail": "cannot price a lane we do not serve or cannot resolve",
            }
        options = coverage["options"]
        chosen = next((o for o in options if o["mode"] == args["mode"]), options[0])
        lane = dict(chosen, dest_country=coverage["destination"]["country"])
        return core.estimate_landed_cost(
            weight_kg=args["weight_kg"],
            value_usd=args["value_usd"],
            duty_rate_pct=args["duty_rate_pct"],
            lane=lane,
            incoterm=args.get("incoterm"),
        )

    return {"error": "unknown_tool", "name": name}


@dataclass
class RunResult:
    extraction: dict | None
    tool_calls: list[dict] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_s: float = 0.0
    cost_usd: float = 0.0
    api_turns: int = 0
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
            "error": self.error,
        }


def run_extraction(
    message: str,
    prompt_version: str = "v1",
    model: str | None = None,
    client: anthropic.Anthropic | None = None,
) -> RunResult:
    """Extract structured fields from one inbound message."""
    model = model or config.MODEL
    client = client or anthropic.Anthropic()
    system = load_prompt(prompt_version)

    messages: list[dict] = [{"role": "user", "content": message}]
    result = RunResult(extraction=None)
    started = time.perf_counter()

    try:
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
                break

            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if not tool_uses:
                text = next((b.text for b in response.content if b.type == "text"), None)
                if text is None:
                    result.error = "no_text_block"
                else:
                    result.extraction = json.loads(text)
                break

            messages.append({"role": "assistant", "content": response.content})
            tool_results = []
            for block in tool_uses:
                try:
                    output = dispatch(block.name, block.input)
                    is_error = False
                except core.ToolError as exc:
                    output = {"error": str(exc)}
                    is_error = True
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

    except anthropic.APIError as exc:
        result.error = f"api_error: {type(exc).__name__}: {exc}"
    except json.JSONDecodeError as exc:
        result.error = f"bad_json: {exc}"

    result.latency_s = time.perf_counter() - started
    result.cost_usd = config.cost_usd(model, result.input_tokens, result.output_tokens)
    return result


if __name__ == "__main__":
    body = sys.stdin.read() if not sys.argv[1:] else " ".join(sys.argv[1:])
    print(json.dumps(run_extraction(body).as_dict(), indent=2, default=str))
