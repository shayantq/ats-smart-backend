"""مرزهای مهارت و سابقه؛ هیچ دادهٔ هویتی در دلیل لازم نیست."""

from app.core.rediscovery import criteria, score_profile


def score(required, skills, history=None, years=None, description=""):
    job = dict(title="Backend", skills_required=required, description=description, required_seniority="Senior")
    profile = dict(skills=skills, skill_analysis=dict(experience_entries=history, total_experience_years=years))
    return score_profile(criteria(job), profile)


def test_direction_and_missing_evidence():
    assert score(["Django"], ["Python", "Flask"]) is None
    assert score([], [], [dict(job_title="Backend", is_valid=False)], 12) is None
    assert score(None, None, [None, {}, 42], 3) is None
    result = score(["Python", "python", "SQL"], ["FastAPI"])
    assert result and result[1]["matched_skills"] == ["Python"]
    assert result[1]["required_count"] == 2
    assert score([], ["PostgreSQL"], description="SQL") is not None


def test_relevant_experience_and_seniority():
    entries = [dict(job_title="Backend developer", is_valid=True, company="private")]
    full = score(["Python"], ["Python"], entries, 5)
    partial = score(["Python"], ["Python"], entries, 2)
    skills = score(["Python"], ["Python"])
    assert full and partial and skills
    assert 100 == full[0] > partial[0] > skills[0]
    assert full[1]["relevant_roles"] == 1
    assert "private" not in str(full)
    assert score(["Python"], ["Python"], entries, float("nan")) == score(["Python"], ["Python"], entries)
