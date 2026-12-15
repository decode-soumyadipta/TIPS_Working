import json

with open("docs/manual/ui_dump.json", encoding="utf-8") as f:
    tools = json.load(f)

for t in tools:
    print(f"[{t['group']}] {t['title']} -> {t['attr']}.png ({len(t['rows'])} rows)")

