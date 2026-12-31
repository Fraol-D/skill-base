# skill-base (`v2s`)

Convert educational videos into categorized, canonical, agent-ready `SKILL.md` skills (`agentskills.io` spec) with blind sandbox verification.

> **Status**: Cycle 1 prototype in progress — see [PLAN.md](PLAN.md) for live phase tracking.

## Quickstart (Phase 1)

```powershell
python -m v2s ingest https://www.youtube.com/watch?v=dQw4w9WgXcQ --category backend/docker --transcript-file sample.txt --title "Docker Basics" --date 2026-01-15
python -m v2s list --library skills
```

## Running Tests

```powershell
python -m unittest discover -s tests -v
```
