"""Pinned strategy-compose trials, deliberately outside the runtime manifest."""

from dataclasses import replace
from hashlib import sha256

from app.skills import MAX_CHARS, SKILL_DIR, Skill, SkillError

ROLE = "strategy_compose"
BASE_VERSION = "v0.1"
CHALLENGER_VERSION = "v0.2"
BASE_SHA256 = "536a0bb00a0bacc3df0eb0d562f1f4963596e6a55d9db9f8ed6297f6964deceb"
CHALLENGER_APPENDIX_SHA256 = "7272d547aefa1039a9c55ebd0fee02ff5997c3a82a253a84acab78b108c1fdfc"


def text_digest(text: str) -> str:
    return sha256(text.strip().replace("\r\n", "\n").encode("utf-8")).hexdigest()


def pinned_skill(version: str) -> Skill:
    """Build only the registered trial versions; never select a runtime champion."""
    if version not in {BASE_VERSION, CHALLENGER_VERSION}:
        raise SkillError(f"未知策略生成实验版本：{version}")
    base = (SKILL_DIR / "strategy-compose.md").read_text(encoding="utf-8").strip()
    if text_digest(base) != BASE_SHA256:
        raise SkillError("策略生成基线正文已变更，不能继续使用此前锁定的 v0.1 实验")
    skill = Skill("strategy-compose", BASE_VERSION, "experiment", (ROLE,), "冻结基线", base)
    if version == BASE_VERSION:
        return skill
    appendix = (SKILL_DIR / "challengers" / "strategy-compose-v0.2.md").read_text(encoding="utf-8").strip()
    if text_digest(appendix) != CHALLENGER_APPENDIX_SHA256:
        raise SkillError("策略生成 v0.2 的冻结附注已变更")
    text = f"{base}\n\n{appendix}"
    if len(text) > MAX_CHARS:
        raise SkillError("策略生成挑战版正文超过技能长度上限")
    return replace(skill, version=version, summary="同批按主要收益假设去除变体", text=text)
