# skill-base (`v2s`)

Convert educational videos into categorized, canonical, agent-ready `SKILL.md` skills (`agentskills.io` spec) with blind sandbox verification.

> **Status**: Cycle 1 prototype in progress — see [PLAN.md](PLAN.md) for live phase tracking.

## Quickstart

```powershell
# Generate a canonical skill under skills/backend-docker/
python -m v2s ingest https://www.youtube.com/watch?v=dQw4w9WgXcQ --category backend/docker --transcript-file sample.txt --title "Docker Basics" --date 2026-01-15

# List canonical skills
python -m v2s list --library skills
```

## Generated Skill Layout

```text
skills/<category-slug>/
├── SKILL.md                      # YAML frontmatter + thin tagged steps + provenance + badges
└── references/
    ├── commands.md               # Command catalog with provenance & status
    ├── keyframes.md              # Extracted keyframes with exact timestamps
    └── transcript-notes.md       # Timestamped transcript excerpts per video source
```

## Running Tests

```powershell
python -m unittest discover -s tests -v
```
