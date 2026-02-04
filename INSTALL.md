# Clip2Notion Installation

Version: 2.0.0

**Prerequisites**
- macOS 12 Monterey or later
- PopClip v2023.9 or later
- Python 3.11+
- Node.js 18+

**Step 1: Install the PopClip Extension**
```bash
open Clip2Notion.popclipext
```
Confirm the install in PopClip.

**Step 2: Create a Notion Integration**
1. Open Notion Integrations and create a new integration
2. Enable Read, Insert, Update capabilities
3. Copy the Internal Integration Secret (`ntn_...`)

**Step 3: Connect the Target Database**
1. Open the database in Notion
2. Share it with the integration (Connections)
3. Copy the Database ID from the URL

**Step 4: Configure PopClip**
1. PopClip menu bar icon
2. Extensions
3. Clip2Notion
4. Set:
   - Notion API Key
   - Database ID

Settings screen:
![Clip2Notion Settings](Setting.png)

**Verify**
1. Select any text
2. Click the Clip2Notion icon
3. First run installs packages automatically
4. Second run should save to Notion

**Logs**
```bash
tail -f /tmp/clip2notion.log
```

**Reset First-Run State**
```bash
rm ~/.clip2notion_setup_done
```
