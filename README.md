# Clip2Notion

PopClip extension that saves selected text into a Notion database with rich formatting.

Version: 2.0.0  
License: MIT

**Key Features**
- HTML to Markdown conversion preserving links, lists, tables, and code blocks
- LaTeX equation support from `data-math` attributes (Claude/Gemini pages)
- Image URL conversion to Notion image blocks
- Large text support by reading from the system clipboard directly
- First-run auto-install of required Python packages

**System Requirements**
- macOS 12 Monterey or later
- PopClip v2023.9 or later
- Python 3.11+
- Node.js 18+

**Quick Install**
```bash
open Clip2Notion.popclipext
```

**Usage**
1. Select text
2. Click the blue **N** icon in PopClip
3. The selection is saved to your Notion database

**PopClip Settings**
![Clip2Notion Settings](Setting.png)

**Troubleshooting**
```bash
tail -f /tmp/clip2notion.log
```

For setup details, see `INSTALL.md`.
