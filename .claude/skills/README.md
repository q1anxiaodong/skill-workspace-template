# Skills Slot

Place your skill folders here. Each skill should have a `SKILL.md` file at its root.

## Structure

```
.claude/skills/
  your-skill-name/
    SKILL.md          ← skill definition (required)
    scripts/          ← supporting scripts (optional)
    prompts/          ← prompt templates (optional)
    ...
```

## How It Works

1. The `task_agent` discovers skills by listing this directory
2. When invoked, the agent follows the workflow defined in the skill's `SKILL.md`
3. Skills execute in the session sandbox with access to all configured tools

## SKILL.md Format

A SKILL.md file should define:
- **Overview**: what the skill does
- **Workflow**: step-by-step instructions for the agent to follow
- **Validation**: how to verify each step's output
- **Output**: what files or artifacts the skill produces

See the [Claude Code Skills documentation](https://docs.claude.codes/skills) for the full specification.
