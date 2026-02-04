# Codex Guide for Clip2Notion

This file is for AI contributors and maintainers.

**Project Overview**
Clip2Notion is a PopClip extension that saves selected text to a Notion database while preserving formatting.

Version: 2.0.0  
Author: beret21  
License: MIT

**Architecture**
Data flow:
User selection -> PopClip copy -> system clipboard -> `save_to_notion.sh` -> `Clip2Notion.py` -> Notion API via MCP

Key files:
- `Clip2Notion.popclipext/Config.yaml`: PopClip extension config
- `Clip2Notion.popclipext/save_to_notion.sh`: wrapper, dependency install, logging
- `Clip2Notion.popclipext/Clip2Notion.py`: HTML to Markdown to Notion blocks
- `Clip2Notion.popclipext/icon.svg`: extension icon

**Runtime Dependencies**
- Python 3.11+
- Node.js 18+ (for `npx`)
- Python packages: `aiohttp`, `python-dotenv`, `markdownify`, `mcp`

**Notion API Path**
- Uses MCP client in Python
- Spawns `npx -y @ramidecodes/mcp-server-notion`
- Creates a page in the target database, then appends blocks in batches

**PopClip Config**
- Options: Notion API Key, Database ID
- Action: `save_to_notion.sh` with `before: copy`
- Entitlement: network

**Operational Notes**
- Reads clipboard via `osascript` (HTML) and `pbpaste` (text)
- Notion API constraints are enforced (text length, block count, nesting depth)
- First run auto-installs packages and exits after install
- Logs are written to `/tmp/clip2notion.log`

**Common Dev Tasks**
```bash
# Watch logs
tail -f /tmp/clip2notion.log

# Reset first-run state
rm ~/.clip2notion_setup_done

# Reinstall extension
open Clip2Notion.popclipext
```

**Known Assumptions**
- The Notion database title property is named "이름" in `Clip2Notion.py`
  - If the DB uses a different title property name, page creation will fail
  - Consider making this configurable in future revisions
