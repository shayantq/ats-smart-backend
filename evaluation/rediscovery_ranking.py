"""Paired synthetic ranking, with both tie orders. No provider calls."""

import json
from math import log2
from time import perf_counter

from app.core.rediscovery import criteria, score_profile
from app.core.semantic_matching import facts, rerank, snapshot

CASES = (
    ("Backend", "FastAPI", "Django", "Jira"),
    ("Frontend", "Vue.js", "React", "Redis"),
    ("Database", "PostgreSQL", "MySQL", "Sketch"),
    ("Cloud", "Azure", "AWS", "Flask"),
    ("Design", "Figma", "Adobe XD", "Docker"),
    ("ML", "TensorFlow", "PyTorch", "SQL Server"),
)


def ndcg(order, labels):
    def gain(values):
        return sum((2**v - 1) / log2(i + 2) for i, v in enumerate(values))

    return gain([labels[i] for i in order]) / gain(sorted(labels.values(), reverse=True))


def measure(catalog):
    scores = []
    started = perf_counter()
    for title, target, near, other in CASES:
        req = criteria(dict(title=title, skills_required=[target], description="", required_seniority=None))
        for reverse in [True, False]:
            options = [(other, 0), (near, 1), (target, 2)]
            labels = {}
            shortlist = []
            for i, (skill, grade) in enumerate(options[::-1] if reverse else options):
                profile = dict(
                    skills=[skill], skill_analysis={"experience_entries": [dict(job_title=title, is_valid=True)]}
                )
                result = score_profile(req, profile)
                assert result
                score, ev = result
                labels[i] = grade
                shortlist.append(((-score, i, i), ev, facts(profile) if catalog else None))
            ranked = rerank(shortlist, req, catalog) if catalog else sorted(shortlist)
            order = [r[0][1] for r in ranked]
            scores.append((ndcg(order, labels), labels[order[0]] == 2, labels[order[1]] == 1))
    elapsed = perf_counter() - started
    return dict(
        ndcg=sum(s[0] for s in scores) / len(scores),
        exact_first=sum(s[1] for s in scores),
        transferable_second=sum(s[2] for s in scores),
        jobs=len(scores),
        profiles_per_second=round(36 / elapsed),
    )


if __name__ == "__main__":
    print(json.dumps(dict(internal=measure(None), hybrid=measure(snapshot()))))
