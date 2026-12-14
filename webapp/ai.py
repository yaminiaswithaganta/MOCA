"""
One place that talks to an AI model, used by "Ask the manual" and the PDF report's summary.

Uses Claude when ANTHROPIC_API_KEY is set, otherwise OpenAI when OPENAI_API_KEY is set.
"""

import os

import anthropic
import openai

CLAUDE_MODEL = os.environ.get("MOCA_MANUAL_MODEL", "claude-opus-5-5")
OPENAI_MODEL = os.environ.get("MOCA_OPENAI_MODEL", "gpt-5.4-mini")
# tried in turn when OpenAI says the model above no longer exists (gpt-5-mini was retired in 2026
# and every AI feature failed until the default was changed)
OPENAI_FALLBACKS = ["gpt-5.4-mini", "gpt-5.5"]

# what callers catch, whichever service answered
AuthError = (anthropic.AuthenticationError, openai.AuthenticationError)
RateLimited = (anthropic.RateLimitError, openai.RateLimitError)
Failed = (anthropic.APIStatusError, anthropic.APIConnectionError,
          openai.APIStatusError, openai.APIConnectionError)

_clients = {}
_openai_model = [OPENAI_MODEL]        # the model in use; moves to a fallback if this one is retired


def provider():
    """Which AI answers: "claude" if its key is set, else "openai", else None."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "claude"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return None


def model_name():
    """The model that writes, as printed under the report's AI sections."""
    return {"claude": f"{CLAUDE_MODEL} (Anthropic)", "openai": f"{_openai_model[0]} (OpenAI)"}.get(provider())


def complete(system, prompt):
    """The model's text reply to one prompt."""
    if provider() == "openai":
        return _openai(system, prompt)
    client = _clients.setdefault("claude", anthropic.Anthropic())
    response = client.beta.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=16000,
        system=system,
        output_config={"effort": "low"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",                     # if a safety check declines, another model answers
        messages=[{"role": "user", "content": prompt}],
    )
    if response.stop_reason == "refusal":
        return ""
    return "".join(b.text for b in response.content if b.type == "text").strip()


def _openai(system, prompt):
    client = _clients.setdefault("openai", openai.OpenAI())
    models = [_openai_model[0]] + [m for m in OPENAI_FALLBACKS if m != _openai_model[0]]
    for i, model in enumerate(models):
        try:
            response = client.responses.create(model=model, instructions=system, input=prompt)
        except openai.NotFoundError:          # retired or unknown model: try the next one
            if i == len(models) - 1:
                raise
            continue
        _openai_model[0] = model
        return response.output_text.strip()
