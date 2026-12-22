"""Unit tests for model-series conditional guidance and per-task worker overrides (DN051)."""

from __future__ import annotations

import pytest

from tsw import guidance
from tsw.config import DEFAULTS, load_config
from tsw.errors import TswError
from tsw.home import Home


@pytest.mark.use_case("UC-GUIDE-001")
def test_validate_worker_accepts_valid_and_rejects_invalid() -> None:
    assert guidance.validate_worker(None) == {}
    assert guidance.validate_worker({}) == {}
    assert guidance.validate_worker(
        {"model": " gemini-4-neon ", "effort": "high", "author_model": "gpt-6.3-astra"}
    ) == {"model": "gemini-4-neon", "effort": "high", "author_model": "gpt-6.3-astra"}

    for bad in (
        "gpt-6.3-astra",
        {"unknown": "x"},
        {"model": "   "},
        {"model": "bad model!"},
        {"effort": "turbo"},
        {"author_model": ""},
        {"author_model": "bad/model"},
    ):
        with pytest.raises(TswError) as exc:
            guidance.validate_worker(bad)
        assert exc.value.details.get("reason") == "invalid_input"


@pytest.mark.use_case("UC-GUIDE-001")
def test_matches_series_is_case_insensitive_prefix() -> None:
    assert guidance.matches_series("gpt-6.3-astra", ["gpt-"])
    assert guidance.matches_series(" GPT-6-astra ", ["gpt-"])
    assert guidance.matches_series("gpt-5.3-codex", ["gpt-"])
    assert not guidance.matches_series("gemini-4-neon", ["gpt-"])
    assert not guidance.matches_series("claude-opus-5-5", ["gpt-"])
    assert not guidance.matches_series(None, ["gpt-"])
    assert not guidance.matches_series("", ["gpt-"])


@pytest.mark.use_case("UC-GUIDE-001")
def test_worker_resolution_precedence(home: Home) -> None:
    config = load_config(
        home,
        main_layer={"roles": {"worker": {"model": "gpt-6.3-astra", "effort": "high"}}},
    ).require_valid()

    plain = {"worker": "{}"}
    assert guidance.resolve_worker(config, plain) == {"model": "gpt-6.3-astra", "effort": "high"}
    assert guidance.effective_author_model(config, plain) == "gpt-6.3-astra"

    # Frozen attempt launch model overrides current global default.
    frozen = {"worker_model": "claude-opus-5-5", "worker_effort": "medium"}
    assert guidance.effective_worker_model(config, plain, frozen) == "claude-opus-5-5"
    assert guidance.effective_author_model(config, plain, frozen) == "claude-opus-5-5"

    # Explicit author_model overrides frozen attempt model (Neon supervising Codex CLI).
    supervised = {
        "worker": '{"model":"gemini-4-neon","effort":"high","author_model":"gpt-6.3-astra"}'
    }
    neon_attempt = {"worker_model": "gemini-4-neon", "worker_effort": "high"}
    assert guidance.effective_worker_model(config, supervised, neon_attempt) == "gemini-4-neon"
    assert guidance.effective_author_model(config, supervised, neon_attempt) == "gpt-6.3-astra"
    desc = guidance.describe_worker(config, supervised, neon_attempt)
    assert desc["model"] == "gemini-4-neon"
    assert desc["author_model"] == "gpt-6.3-astra"
    assert desc["sources"] == {"model": "attempt", "effort": "attempt", "author_model": "task"}


@pytest.mark.use_case("UC-GUIDE-001")
def test_model_guidance_config_defaults_and_validation(home: Home) -> None:
    assert DEFAULTS["model_guidance"] == {"enabled": False, "series": {}}

    # Old config without model_guidance stays valid and disabled by default.
    legacy = load_config(home, main_layer={"version": 1})
    assert legacy.valid
    assert legacy.get("model_guidance.enabled") is False
    assert legacy.get("model_guidance.series") == {}

    # Built-in preset validates cleanly.
    preset = load_config(home, main_layer={"model_guidance": guidance.default_gpt_preset()})
    assert preset.valid
    assert preset.get("model_guidance.enabled") is True

    # Invalid builtin, empty prefix, or missing file are rejected.
    bad_builtin = load_config(
        home,
        main_layer={
            "model_guidance": {
                "enabled": True,
                "series": {
                    "gpt": {
                        "match_prefixes": [""],
                        "kinds": ["code"],
                        "author_brief": "builtin:does-not-exist",
                        "review_of_author": "config/prompts/missing.md",
                    }
                },
            }
        },
    )
    assert not bad_builtin.valid
    joined = "\n".join(bad_builtin.problems)
    assert "match_prefixes[0]" in joined
    assert "does-not-exist" in joined
    assert "missing.md" in joined

    # Missing or empty match_prefixes / kinds must fail validation (no silent no-op).
    missing_fields = load_config(
        home,
        main_layer={
            "model_guidance": {
                "enabled": True,
                "series": {
                    "gpt_empty": {"match_prefixes": [], "kinds": []},
                    "gpt_missing": {"author_brief": "builtin:gpt-trust-boundary"},
                },
            }
        },
    )
    assert not missing_fields.valid
    msg = "\n".join(missing_fields.problems)
    assert "gpt_empty.match_prefixes" in msg
    assert "gpt_empty.kinds" in msg
    assert "gpt_missing.match_prefixes" in msg
    assert "gpt_missing.kinds" in msg

    # Existing relative file override is accepted.
    custom = home.path("config/prompts/custom.md")
    custom.parent.mkdir(parents=True, exist_ok=True)
    custom.write_text("## Custom Guidance\nKeep boundaries clean.", encoding="utf-8")
    ok_file = load_config(
        home,
        main_layer={
            "model_guidance": {
                "enabled": True,
                "series": {
                    "gpt": {
                        "match_prefixes": ["gpt-"],
                        "kinds": ["code"],
                        "author_brief": "config/prompts/custom.md",
                    }
                },
            }
        },
    )
    assert ok_file.valid
    assert "Keep boundaries clean." in guidance.brief_sections(
        home,
        ok_file,
        {"kind": "code", "worker": '{"model":"gpt-6.3-astra"}'},
    )


@pytest.mark.use_case("UC-GUIDE-001")
def test_three_way_injection_matrix(home: Home) -> None:
    disabled = load_config(home, main_layer={"version": 1}).require_valid()
    enabled = load_config(
        home,
        main_layer={
            "roles": {"worker": {"model": "gpt-6.3-astra", "effort": "high"}},
            "model_guidance": guidance.default_gpt_preset(),
        },
    ).require_valid()

    gpt_code = {"kind": "code", "worker": '{"model":"gpt-6.3-astra"}'}
    neon_supervising_gpt = {
        "kind": "design",
        "worker": '{"model":"gemini-4-neon","author_model":"gpt-6.3-astra"}',
    }
    neon_code = {"kind": "code", "worker": '{"model":"gemini-4-neon"}'}
    gpt_research = {"kind": "research", "worker": '{"model":"gpt-6.3-astra"}'}

    # Disabled keeps old behavior (empty).
    assert guidance.brief_sections(home, disabled, gpt_code) == ""
    assert guidance.review_sections(home, disabled, gpt_code, reviewer_model="gemini-4-neon") == ""

    # Research kind is never injected.
    assert guidance.brief_sections(home, enabled, gpt_research) == ""
    assert (
        guidance.review_sections(home, enabled, gpt_research, reviewer_model="gemini-4-neon") == ""
    )
    assert (
        guidance.review_sections(home, enabled, gpt_research, reviewer_model="gpt-6.3-astra") == ""
    )

    # 1. GPT independent author + Neon reviewer -> Rule A in brief, Rule B in review.
    brief_1 = guidance.brief_sections(home, enabled, gpt_code)
    assert "安全与信任边界约束" in brief_1
    assert "过度防御与信任边界反审清单" not in brief_1
    rev_1 = guidance.review_sections(home, enabled, gpt_code, reviewer_model="gemini-4-neon")
    assert "过度防御与信任边界反审清单" in rev_1
    assert "评审边界约束" not in rev_1

    # 2. Neon supervising GPT -> BOTH Rule A and Rule B in brief.
    brief_2 = guidance.brief_sections(home, enabled, neon_supervising_gpt)
    assert "安全与信任边界约束" in brief_2
    assert "过度防御与信任边界反审清单" in brief_2

    # 3. Neon independent author + GPT reviewer (P-9) -> empty brief, Rule C in review.
    assert guidance.brief_sections(home, enabled, neon_code) == ""
    rev_3 = guidance.review_sections(home, enabled, neon_code, reviewer_model="gpt-6.3-astra")
    assert "评审边界约束" in rev_3
    assert "过度防御与信任边界反审清单" not in rev_3

    # 4. Custom series explicitly opting into research honors its configured kinds.
    custom_research = load_config(
        home,
        main_layer={
            "model_guidance": {
                "enabled": True,
                "series": {
                    "gpt": {
                        "match_prefixes": ["gpt-"],
                        "kinds": ["research"],
                        "author_brief": "builtin:gpt-trust-boundary",
                        "review_of_author": "builtin:review-gpt-overdefense",
                    }
                },
            }
        },
    ).require_valid()
    assert "安全与信任边界约束" in guidance.brief_sections(home, custom_research, gpt_research)
    assert "过度防御与信任边界反审清单" in guidance.review_sections(
        home, custom_research, gpt_research, reviewer_model="gemini-4-neon"
    )
