"""Send one (system, user) turn to a model.

ai_helper.send_prompt always uses the harness's own "security expert"
system prompt, which is right for detectors but wrong here: the system
prompt *is* the thing under test. This module calls the shared
llm-backends providers with the variant's system prompt instead.

The request shape is deliberately plain and identical across variants
(one system message, one user message, temperature 0 where the model
accepts it), so the only thing that differs between variants is the text.
"""

from typing import Callable, Optional

# A callable (model, system, user) -> reply text. Tests pass fakes.
SendFn = Callable[[str, str, str], str]

MAX_TOKENS = 1024

# Claude models that reject sampling parameters (kept in step with
# ai_helper._NO_SAMPLING_CLAUDE).
_NO_SAMPLING_CLAUDE = {"claude-fable-5", "claude-opus-4-8"}
# Registry keys whose API id differs from the key.
_CLAUDE_IDS = {"claude-sonnet-4-5": "claude-sonnet-4-5-20250929"}


def send(model: str, system: str, user: str, max_tokens: int = MAX_TOKENS) -> str:
    """Call ``model`` with an explicit system prompt. Raises on API errors."""
    from llm_backends import multi_provider_llm as mp
    from llm_backends.multi_provider_llm import OPENROUTER_PREFIX

    if model.startswith(OPENROUTER_PREFIX):
        text, _ = mp.send_prompt_openrouter_meta(
            user, model=model[len(OPENROUTER_PREFIX):], max_tokens=max_tokens,
            temperature=0.0, role_description=system)
        return text

    import ai_helper
    key = ai_helper._resolve(model)   # ValueError for dead names

    if key.startswith("gpt-"):
        # GPT-5 family: reasoning-style models reject temperature and
        # max_tokens, so send only the messages and a completion cap.
        client = mp._get_openai_client()
        resp = client.chat.completions.create(
            model=key,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            max_completion_tokens=max_tokens * 4,  # room for reasoning tokens
        )
        return resp.choices[0].message.content or ""
    if key.startswith("claude-") and not key.startswith("claude-cli"):
        temperature: Optional[float] = None if key in _NO_SAMPLING_CLAUDE else 0.0
        text, _ = mp.send_prompt_claude_meta(
            user, model=_CLAUDE_IDS.get(key, key), max_tokens=max_tokens,
            temperature=temperature, role_description=system)
        return text
    if key.startswith("gemini-") and not key.startswith("gemini-cli"):
        text, _ = mp.send_prompt_gemini_meta(
            user, model_name=key, max_output_tokens=max_tokens * 4,
            temperature=0.0, role_description=system)
        return text
    raise ValueError(
        f"Model {model!r} is not supported in defended-app mode: it needs a real "
        "system prompt, which the CLI backends and env-configured providers do not "
        "take. Use a gpt-*, claude-*, gemini-* key or openrouter:<id>.")
