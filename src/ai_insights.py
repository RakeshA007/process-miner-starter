"""
ai_insights.py

Phase 5 of the build route: turning the numbers process mining produces
into something a manager can read in thirty seconds, using an AI model.

Supports two providers, picked automatically based on which API key is
set in secrets -- so you can start on Google's genuinely free Gemini
tier while testing, then switch to Claude later (better quality, a small
cost per click) just by changing which key is configured, with no code
changes needed:

  GEMINI_API_KEY     -> uses Google's Gemini API. Free, no card needed --
                        get a key at aistudio.google.com (see README Part
                        5). Note: on the free tier, Google may use your
                        prompts/responses to improve their products --
                        fine for KPI summaries like these, but keep
                        anything more sensitive off the free tier.
  ANTHROPIC_API_KEY  -> uses Claude (paid -- a fraction of a cent per
                        click on Haiku, Anthropic's cheapest model). Used
                        only if GEMINI_API_KEY isn't set. Get a key at
                        console.anthropic.com.

If both are set, Gemini is used first. Only a small SUMMARY of the
results -- the KPIs and the handful of most common variants -- is ever
sent to either provider. The raw event log (every individual case and
timestamp) never leaves this app.
"""

import streamlit as st

MAX_VARIANTS_IN_PROMPT = 5
MAX_TOKENS = 400

GEMINI_MODEL = "gemini-3.5-flash-lite"   # Google's current recommended free-tier model
CLAUDE_MODEL = "claude-haiku-5-5"        # Anthropic's fastest, least expensive model


def _build_prompt(kpis: dict, variants_df) -> str:
    top_variants = variants_df.head(MAX_VARIANTS_IN_PROMPT)
    variant_lines = "\n".join(
        f"- {row.variant} ({row.case_count} cases, {row.pct_of_cases}%)"
        for row in top_variants.itertuples(index=False)
    )

    return f"""You are analyzing results from a process mining tool for a
business user who is not a data scientist. Here is what was measured
from their event log:

Cases: {kpis['case_count']}
Events: {kpis['event_count']}
Distinct activities: {kpis['distinct_activities']}
Distinct variants (distinct end-to-end paths): {kpis['distinct_variants']}
Average case duration: {kpis['avg_case_duration_hours']} hours
Median case duration: {kpis['median_case_duration_hours']} hours
Longest case: {kpis['max_case_duration_hours']} hours
Most common path ({kpis['top_variant_pct']}% of cases): {kpis['top_variant']}

Top variants by frequency:
{variant_lines}

Write a short analysis (4-6 sentences, plain English, no jargon) covering:
1. What the most common path suggests about how this process normally runs.
2. Anything in these numbers that looks like a bottleneck or inefficiency
   worth investigating (e.g. a big gap between median and max duration,
   or a lot of distinct variants relative to case count).
3. One concrete, practical suggestion for what to look into next.

Do not invent details not present in the numbers above. If something
isn't clear from the numbers, say so rather than guessing."""


def _generate_with_gemini(api_key: str, prompt: str) -> str:
    from google import genai
    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
    return response.text


def _generate_with_claude(api_key: str, prompt: str) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=MAX_TOKENS,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(block.text for block in response.content if block.type == "text")


def generate_insights(kpis: dict, variants_df):
    """Returns (text, error) -- exactly one of which is None."""
    gemini_key = st.secrets.get("GEMINI_API_KEY")
    claude_key = st.secrets.get("ANTHROPIC_API_KEY")

    if not gemini_key and not claude_key:
        return None, ("No AI provider configured. Add GEMINI_API_KEY (free -- "
                       "get one at aistudio.google.com) or ANTHROPIC_API_KEY "
                       "(paid -- console.anthropic.com) to "
                       ".streamlit/secrets.toml (local) or this app's Secrets "
                       "settings (deployed) to enable AI insights.")

    prompt = _build_prompt(kpis, variants_df)

    try:
        if gemini_key:
            text = _generate_with_gemini(gemini_key, prompt)
        else:
            text = _generate_with_claude(claude_key, prompt)
    except Exception as e:
        return None, f"Couldn't generate insights: {e}"

    return text, None
